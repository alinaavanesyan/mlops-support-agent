import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    tokens: dict[str, str] = field(default_factory=dict, repr=False)
    config_path: Path = Path("configs/baseline.toml")
    domain_url: str = "http://nimbusdesk:8001"
    traces_url: str = "http://jaeger:16686"
    otlp_endpoint: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_ca_bundle: str = ""

    @classmethod
    def from_env(cls, *, require_tokens: bool = False) -> "Settings":
        tokens = json.loads(os.environ.get("NIMBUS_AUTH_TOKENS", "{}"))
        if not isinstance(tokens, dict) or any(
            not isinstance(user, str) or not isinstance(token, str) or len(token) < 32
            for user, token in tokens.items()
        ):
            raise ValueError("NIMBUS_AUTH_TOKENS must map user IDs to tokens of at least 32 chars")
        if len(set(tokens.values())) != len(tokens):
            raise ValueError("Authentication tokens must be unique")
        if require_tokens and not tokens:
            raise ValueError("Configure NIMBUS_AUTH_TOKENS before starting the domain API")
        return cls(
            database_url=os.environ["DATABASE_URL"],
            tokens=tokens,
            config_path=Path(os.environ.get("CONFIG_PATH", "configs/baseline.toml")),
            domain_url=os.environ.get("NIMBUS_URL", "http://nimbusdesk:8001"),
            traces_url=os.environ.get("TRACES_URL", "http://jaeger:16686"),
            otlp_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"),
            llm_base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
            llm_model=os.environ.get("LLM_MODEL", ""),
            llm_api_key=os.environ.get("LLM_API_KEY", ""),
            llm_ca_bundle=os.environ.get("LLM_CA_BUNDLE", ""),
        )

    def configuration(self) -> dict:
        content = self.config_path.read_bytes()
        config = tomllib.loads(content.decode())
        config["sha256"] = hashlib.sha256(content).hexdigest()
        return config
