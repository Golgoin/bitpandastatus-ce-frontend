import pytest

import api as api_module
from api import get_internal_broker_catalog


class FakeDatabase:
    @staticmethod
    def get_broker_catalog():
        return [
            {
                "id": "asset-1",
                "symbol": "BTC",
                "name": "Bitcoin",
                "type": "cryptocoin",
                "group": "coin",
                "isin": "TEST123",
            }
        ]


@pytest.mark.asyncio
async def test_internal_broker_catalog_contains_only_selection_fields(monkeypatch):
    monkeypatch.setattr(api_module, "Database", FakeDatabase)

    result = await get_internal_broker_catalog()

    assert result == {
        "assets": [
            {
                "id": "asset-1",
                "symbol": "BTC",
                "name": "Bitcoin",
                "type": "cryptocoin",
                "group": "coin",
                "isin": "TEST123",
            }
        ]
    }
