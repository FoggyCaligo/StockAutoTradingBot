"""Select an adapter without importing provider details into strategy code."""
import os
from pathlib import Path
from dotenv import load_dotenv
from Daily_bot.broker.base import Broker
from Daily_bot.broker.kiwoom_client import KiwoomClient
from Daily_bot.broker.mock_client import MockKiwoomClient
from Daily_bot.broker.toss_client import TossClient

ROOT = Path(__file__).resolve().parents[1]


def resolve_provider(dry_run: bool = False) -> str:
    load_dotenv(ROOT / ".env")
    provider = os.getenv("BROKER_PROVIDER", "kiwoom").strip().lower()
    if provider not in {"kiwoom", "toss", "mock"}:
        raise ValueError("BROKER_PROVIDER must be kiwoom, toss, or mock")
    return "mock" if dry_run else provider


def build_broker(dry_run: bool, *, enable_trading: bool | None = None) -> Broker:
    provider = resolve_provider(dry_run)
    if provider == "mock":
        return MockKiwoomClient()
    if provider == "toss":
        return TossClient(is_real_trade=enable_trading)
    return KiwoomClient(is_real_trade=enable_trading)


def storage_paths(provider: str, db: Path, logs: Path) -> tuple[Path, Path]:
    if provider == "kiwoom":
        return db, logs
    return db.parent / "broker_state" / provider / db.name, logs / provider
