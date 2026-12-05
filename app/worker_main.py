import asyncio
import logging
import signal

from app.bot import bot, dp
from app.config import settings
from app.database import db
from app.ton_service import ton_service
from app.wallet_service import wallet_service
from app.worker import watcher_loop

logger = logging.getLogger("snapdeal.worker_runtime")


async def run_worker() -> None:
    """Run Telegram polling and blockchain jobs in one dedicated Render worker."""
    await db.connect()
    wallet_service.bind(db.pool)
    ton_service.init_wallet()

    stop_event = asyncio.Event()
    watcher_task = asyncio.create_task(watcher_loop(stop_event))
    polling_task = None
    stop_task = asyncio.create_task(stop_event.wait())

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            # Signal handlers are not available in every local/test runtime.
            pass

    try:
        if bot:
            # Preserve queued Telegram updates across worker restarts.
            await bot.delete_webhook(drop_pending_updates=False)
            polling_task = asyncio.create_task(
                dp.start_polling(
                    bot,
                    handle_signals=False,
                    close_bot_session=False,
                )
            )
            logger.info("Telegram polling started in dedicated worker")
        else:
            logger.warning("BOT_TOKEN is empty; Telegram polling is disabled")

        wait_for = {stop_task}
        if polling_task:
            wait_for.add(polling_task)
        done, _ = await asyncio.wait(wait_for, return_when=asyncio.FIRST_COMPLETED)

        if polling_task and polling_task in done:
            # Surface polling failures so Render restarts the worker.
            await polling_task
    finally:
        stop_event.set()
        stop_task.cancel()

        if polling_task and not polling_task.done():
            try:
                await dp.stop_polling()
                await asyncio.wait_for(polling_task, timeout=15)
            except (RuntimeError, asyncio.TimeoutError):
                polling_task.cancel()
        if polling_task:
            await asyncio.gather(polling_task, return_exceptions=True)

        watcher_task.cancel()
        await asyncio.gather(watcher_task, return_exceptions=True)

        if bot:
            await bot.session.close()
        await db.close()
        logger.info("SnapDeal background worker stopped")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(run_worker())
