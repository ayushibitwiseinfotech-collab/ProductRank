
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    AGENT_REGISTRATION_TOKEN: SecretStr = SecretStr("")

    # -----------------------------------------
    # SHOPIFY STORE CONFIGURATION
    # -----------------------------------------

    SHOPIFY_STORE_DOMAIN: str

    SHOPIFY_CLIENT_ID: str

    SHOPIFY_CLIENT_SECRET: SecretStr

    SHOPIFY_API_VERSION: str = "2026-07"

    SHOPIFY_TOKEN_ENCRYPTION_KEY: SecretStr = SecretStr("")

    SHOPIFY_SCOPES: str = "read_products,write_products,write_files"

    SHOPIFY_REDIRECT_URI: str = ""

    # Deprecated compatibility setting.
    # The new authentication manager does not use this.
    SHOPIFY_ADMIN_ACCESS_TOKEN: str = ""

    # -----------------------------------------
    # MONGODB CONFIGURATION
    # -----------------------------------------

    MONGODB_URI: str

    MONGODB_DATABASE: str = "shopify_agent_platform"

    # -----------------------------------------
    # AI CONFIGURATION
    # -----------------------------------------

    AI_PROVIDER: str = "gemini"

    GEMINI_API_KEY: str = ""

    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    GEMINI_API_KEYS: str = ""

    GEMINI_MODELS: str = ""

    OLLAMA_BASE_URL: str = "http://localhost:11434"

    OLLAMA_MODELS: str = "qwen2.5:3b"

    GROK_API_KEY: str = ""

    GROK_API_KEYS: str = ""

    GROK_MODELS: str = ""

    AI_PROVIDER_COOLDOWN_SECONDS: int = 60

    AI_RETRY_DELAY_SECONDS: float = 5

    AI_MAX_RETRIES_PER_REQUEST: int = 1

    GROQ_API_KEY: str = ""

    GROQ_MODEL: str = "openai/gpt-oss-120b"

    GROQ_MODELS: str = ""

    # Image vision configuration for analyzing existing Shopify product images.
    # Actual Cloudflare image generation is implemented in app.cloudflare_image_generation.
    
    IMAGE_VISION_MODEL: str = "gemini-3.5-flash-lite"

    # -----------------------------------------
    # CLOUDFLARE FREE IMAGE GENERATION
    # -----------------------------------------

    CLOUDFLARE_ACCOUNT_ID: str = ""

    CLOUDFLARE_API_TOKEN: SecretStr = SecretStr("")

    # -----------------------------------------
    # FRONTEND CONFIGURATION
    # -----------------------------------------

    CORS_ORIGINS: str = ""

    # -----------------------------------------
    # AGENT CONFIGURATION
    # -----------------------------------------

    MAX_PRODUCTS_PER_AUDIT: int = 50

    MIN_DESCRIPTION_WORDS: int = 35

    # -----------------------------------------
    # CONVERSATION & CHAT CONFIGURATION
    # -----------------------------------------

    CONVERSATION_HISTORY_LIMIT: int = 50

    PLANNER_MAX_HISTORY_MESSAGES: int = 20

    PLANNER_MAX_HISTORY_CHARS: int = 12000

    # -----------------------------------------
    # ENVIRONMENT CONFIGURATION
    # -----------------------------------------

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


# One shared settings object for the application.
settings = Settings()
