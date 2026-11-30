from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    telegram_bot_token: SecretStr = Field(min_length=1)
    ubas_bot_database_url: SecretStr = Field(min_length=1)
    ubas_backend_api_url: HttpUrl
    ubas_site_url: HttpUrl
