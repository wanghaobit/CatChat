"""Run the ClawChat chat server with uvicorn."""

from __future__ import annotations


def main() -> None:
    import uvicorn

    from .app import create_app
    from .config import ServerConfig, load_dotenv_if_present

    load_dotenv_if_present()
    config = ServerConfig.from_env()
    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port)


if __name__ == "__main__":
    main()
