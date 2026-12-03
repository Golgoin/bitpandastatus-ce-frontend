import yaml
from pathlib import Path
from pydantic import BaseModel
from dotenv import load_dotenv

# Auto-load .env from repository root if present
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ENV_PATH, override=False)

class FetcherConfig(BaseModel):
    settings: bool = False
    staking: bool = False
    margin: bool = False
    fusion_api: bool = False
    broker_assets: bool = False
    networks: bool = False
    ohlc_history: bool = False
    statuspage_reconciliation: bool = False

class IntervalConfig(BaseModel):
    settings: int = 120
    staking: int = 300
    margin: int = 60
    fusion: int = 600
    broker_assets: int = 600
    networks: int = 600
    ohlc_history: int = 86400
    statuspage_reconciliation: int = 300

class NotificationConfig(BaseModel):
    enabled: bool = False

class SchedulerConfig(BaseModel):
    max_instances: int = 1
    coalesce: bool = True
    misfire_grace_time: int = 60

class FetcherNetworkConfig(BaseModel):
    timeout_total: int = 20
    timeout_connect: int = 5
    timeout_sock_read: int = 15
    max_attempts: int = 2
    backoff_seconds: float = 1.0
    error_alert_cooldown_seconds: int = 900
    recovery_alerts_enabled: bool = True

class AppConfig(BaseModel):
    fetchers: FetcherConfig = FetcherConfig()
    intervals: IntervalConfig = IntervalConfig()
    notifications: NotificationConfig = NotificationConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    fetcher_network: FetcherNetworkConfig = FetcherNetworkConfig()

def load_config(config_path: str = "config.yaml") -> AppConfig:
    path = Path(config_path)
    if not path.exists():
        # Return defaults if file doesn't exist
        return AppConfig()
    
    with open(path, "r") as f:
        data = yaml.safe_load(f)
        return AppConfig(**data)

# Global config instance
config = load_config()
