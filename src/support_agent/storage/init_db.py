from support_agent.core.config import get_settings
from support_agent.storage.db import SupportStore
from support_agent.storage.seed import seed_demo_data


def main() -> None:
    settings = get_settings()
    store = SupportStore(settings)
    store.init_schema()
    counts = seed_demo_data(store)
    print(f"[{settings.storage_backend}] schema initialized, seeded: {counts}")


if __name__ == "__main__":
    main()
