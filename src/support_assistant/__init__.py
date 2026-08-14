import uvicorn

from support_assistant.config import get_settings


def main() -> None:
    s = get_settings()
    print(f"running on {s.host}:{s.port}")
    uvicorn.run("support_assistant.app:app", host=s.host, port=s.port, reload=True)

if __name__ == "__main__":
    main()