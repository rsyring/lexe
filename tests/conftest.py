import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if 'integration' in config.option.markexpr:
        return

    skip_integration = pytest.mark.skip(
        reason='integration tests only run when selected with -m integration',
    )
    for item in items:
        if item.get_closest_marker('integration') is not None:
            item.add_marker(skip_integration)
