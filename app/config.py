from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/shop"

    # Auth
    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    admin_email: str = "admin@shop.com"

    # Redis (checkout lock + chat rate limit)
    redis_url: str = "redis://localhost:6379/0"
    checkout_lock_seconds: int = 30

    # Payment webhook
    webhook_secret: str = "whsec_change-me"
    webhook_tolerance_seconds: int = 300  # reject events older/newer than 5 minutes

    # AI support agent
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    refund_max_paise: int = 50_000  # auto-refund only if total is strictly below Rs 500
    refund_window_hours: int = 48  # ...and within 2 days of purchase
    agent_max_steps: int = 8  # hard cap on LLM/tool loops per message
    chat_rate_limit: int = 10  # messages per user...
    chat_rate_window_seconds: int = 60  # ...per minute


settings = Settings()
