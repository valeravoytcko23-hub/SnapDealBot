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

# A session-level PostgreSQL lock makes the dedicated worker a singleton across
# Render instances. Keep the connection checked out for the entire worker life.
WORKER_ADVISORY_LOCK_ID = 0x534E41504445414C


def initialize_ton_runtime() -> None:
    """Keep the worker read-only unless custody and payout opt-ins are both explicit."""
    if settings.WALLET_CUSTODY_ENABLED and settings.PAYOUT_AUTOMATION_ENABLED:
        ton_service.init_wallet()
        logger.warning("TON signing wallet initialized in dedicated worker")
    else:
        ton_service.init_client()
        logger.info("TON worker running in read-only mode; signing wallet is not loaded")


async def acquire_worker_lock(pool):
    """Acquire the singleton lock or fail startup without starting consumers."""
    connection = await pool.acquire()
    try:
        acquired = await connection.fetchval(
            "SELECT pg_try_advisory_lock($1)", WORKER_ADVISORY_LOCK_ID
        )
        if not acquired:
            raise RuntimeError(
                "Another SnapDeal background worker already holds the singleton lock"
            )
        return connection
    except Exception:
        await pool.release(connection)
        raise


async def release_worker_lock(pool, connection) -> None:
    """Release the session lock before returning its connection to the pool."""
    try:
        await connection.fetchval(
            "SELECT pg_advisory_unlock($1)", WORKER_ADVISORY_LOCK_ID
        )
    finally:
        await pool.release(connection)


async def run_worker() -> None:
    """Run Telegram polling and blockchain jobs in one dedicated Render worker."""
    await db.connect()
    worker_lock_connection = None
    watcher_task = None
    polling_task = None
    stop_task = None

    try:
        worker_lock_connection = await acquire_worker_lock(db.pool)
        wallet_service.bind(db.pool)
        ton_service.init_wallet()

        stop_event = asyncio.Event()
        if settings.WORKER_BLOCKCHAIN_WATCHER_ENABLED:
            watcher_task = asyncio.create_task(watcher_loop(stop_event))
            logger.info("Blockchain watcher started in dedicated worker")
        else:
            logger.info("Worker blockchain watcher is disabled")
        stop_task = asyncio.create_task(stop_event.wait())

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                # Signal handlers are not available in every local/test runtime.
                pass

        if bot and settings.WORKER_TELEGRAM_POLLING_ENABLED:
            # Enable only after Telegram polling has been removed from the API service.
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
            logger.info("Worker Telegram polling is disabled; API remains the poller")

        wait_for = {stop_task}
        if polling_task:
            wait_for.add(polling_task)
        done, _ = await asyncio.wait(wait_for, return_when=asyncio.FIRST_COMPLETED)

        if polling_task and polling_task in done:
            # Surface polling failures so Render restarts the worker.
            await polling_task
    finally:
        if 'stop_event' in locals():
            stop_event.set()
        if stop_task:
            stop_task.cancel()

        if polling_task and not polling_task.done():
            try:
                await dp.stop_polling()
                await asyncio.wait_for(polling_task, timeout=15)
            except (RuntimeError, asyncio.TimeoutError):
                polling_task.cancel()
        if polling_task:
            await asyncio.gather(polling_task, return_exceptions=True)

        if watcher_task:
            watcher_task.cancel()
            await asyncio.gather(watcher_task, return_exceptions=True)

        if bot:
            await bot.session.close()
        if worker_lock_connection is not None:
            try:
                await release_worker_lock(db.pool, worker_lock_connection)
            except Exception:
                logger.exception("Unable to release worker singleton lock cleanly")
        await db.close()
        logger.info("SnapDeal background worker stopped")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(run_worker())
