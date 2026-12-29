import builtins
import inspect
import json
import sys
from collections import ChainMap
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
from pytest_mock import MockerFixture

import magento
from magento import AsyncMagento, Magento, MagentoAssertionError, MagentoException, async_client
from magento.async_batches import AsyncBatchGetter, AsyncBatchSaver, AsyncProductBatchGetter, AsyncProductBatchSaver
from magento.async_client import raise_for_response
from magento.client import DEFAULT_SCOPE


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class TemporaryAsyncEnv:
    def __enter__(self) -> dict[str, str]:
        temporary_env: dict[str, str] = {}
        self._environ = async_client.environ
        async_client.environ = ChainMap(temporary_env, async_client.environ)  # type: ignore[assignment]
        return temporary_env

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        async_client.environ = self._environ


def make_client(
    handler: Any,
    *,
    base_url: str = "https://example.com",
    token: str = "secret",
    scope: str = "es",
    read_only: bool = False,
    batch_page_size: int | None = None,
) -> AsyncMagento:
    return AsyncMagento(
        token=token,
        base_url=base_url,
        scope=scope,
        read_only=read_only,
        batch_page_size=batch_page_size,
        transport=httpx2.MockTransport(handler),
        max_retries=None,
    )


def test_method_parity_with_sync_magento() -> None:
    sync_methods = {
        name: fn
        for name, fn in Magento.__dict__.items()
        if not name.startswith("_") and callable(fn)
    }
    async_methods = {
        name: fn
        for name, fn in AsyncMagento.__dict__.items()
        if not name.startswith("_") and callable(fn)
    }

    assert set(async_methods) == set(sync_methods)

    for name, sync_fn in sync_methods.items():
        sync_params = list(inspect.signature(sync_fn).parameters.values())
        async_params = list(inspect.signature(async_methods[name]).parameters.values())

        # AsyncAPISession.request_api uses keyword-only parameters after path (no *args).
        if name == "request_api":
            sync_param_names = [p.name for p in sync_params if p.kind != inspect.Parameter.VAR_POSITIONAL]
            async_param_names = [p.name for p in async_params]
            assert async_param_names == sync_param_names, name
            continue

        assert [p.name for p in async_params] == [p.name for p in sync_params], name
        assert [p.default for p in async_params] == [p.default for p in sync_params], name


def test_async_client_env_and_init() -> None:
    with pytest.raises(RuntimeError, match="Missing API token"):
        AsyncMagento()

    token = "xx-token"
    base_url = "https://xxxx"

    with TemporaryAsyncEnv() as environ:
        environ["PYMAGENTO_TOKEN"] = token
        with pytest.raises(RuntimeError, match="Missing API base URL"):
            AsyncMagento()

    with TemporaryAsyncEnv() as environ:
        environ["PYMAGENTO_BASE_URL"] = base_url
        with pytest.raises(RuntimeError, match="Missing API token"):
            AsyncMagento()

        environ["PYMAGENTO_TOKEN"] = token
        m = AsyncMagento()
        assert str(m.base_url).rstrip("/") == base_url
        assert m.headers["authorization"] == f"Bearer {token}"
        assert m.scope == DEFAULT_SCOPE
        assert m.max_redirects == 0

        scope = "abc"
        environ["PYMAGENTO_SCOPE"] = scope
        assert AsyncMagento().scope == scope

        user_agent = "hello I'm an async test"
        environ["PYMAGENTO_USER_AGENT"] = user_agent
        assert AsyncMagento().headers["user-agent"] == user_agent

    custom = AsyncMagento(token=token, base_url=f"{base_url}/sub/", scope="fr", batch_page_size=42)
    assert custom.PAGE_SIZE == 42
    assert custom.scope == "fr"
    assert str(custom.base_url).rstrip("/") == f"{base_url}/sub"


@pytest.mark.anyio
async def test_request_api_url_scope_async_bulk_and_fields() -> None:
    seen_requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_requests.append(request)
        return httpx2.Response(200, json={"url": str(request.url)})

    async with make_client(handler, base_url="http://test/shop/", scope="toto") as client:
        data = await client.get_json_api("/V1/test/url")
        assert data["url"] == "http://test/shop/rest/toto/V1/test/url"

        resp = await client.request_api("get", "/V1/test/url", async_bulk=True)
        assert resp.json()["url"] == "http://test/shop/rest/toto/async/bulk/V1/test/url"

        resp_default = await client.request_api("get", "/V1/test/url", scope="default", fields="id,sku")
        assert resp_default.json()["url"] == "http://test/shop/rest/V1/test/url?fields=id%2Csku"

    assert seen_requests[0].headers["authorization"] == "Bearer secret"


@pytest.mark.anyio
async def test_request_api_retry(mocker: MockerFixture) -> None:
    sleep_mock = mocker.patch("magento.async_client.asyncio.sleep", autospec=True)
    attempts = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx2.Response(503, text="Service Unavailable")
        return httpx2.Response(200, json={"ok": True})

    async with make_client(handler) as client:
        data = await client.get_json_api("/V1/test", retry=1)
        assert data == {"ok": True}

    assert attempts == 2
    sleep_mock.assert_awaited_once_with(10)


@pytest.mark.anyio
async def test_raise_for_response_and_magento_exception() -> None:
    ok_response = httpx2.Response(200, text="ok")
    raise_for_response(ok_response)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/V1/error/magento"):
            return httpx2.Response(
                400,
                json={
                    "message": "Invalid value for %fieldName",
                    "parameters": {"fieldName": "sku"},
                    "trace": "#0 trace",
                },
            )
        if request.url.path.endswith("/V1/error/plain"):
            return httpx2.Response(500, text="Internal Server Error")
        if request.url.path.endswith("/V1/inventory/get-product-salable-quantity/UNKNOWN/1"):
            return httpx2.Response(404, json={"message": "No such entity.", "parameters": []})
        return httpx2.Response(404, json={"message": "Not found"})

    async with make_client(handler) as client:
        with pytest.raises(MagentoException, match="Invalid value for sku") as exc_info:
            await client.get_json_api("/V1/error/magento")
        assert exc_info.value.trace == "#0 trace"
        assert isinstance(exc_info.value.response, httpx2.Response)
        assert exc_info.value.response.status_code == 400

        with pytest.raises(httpx2.HTTPStatusError) as status_exc:
            await client.get_json_api("/V1/error/plain")
        assert status_exc.value.response.status_code == 500

        # Salability endpoints must raise on 404 even though none_on_404 defaults to True on the client
        assert client.none_on_404
        with pytest.raises(MagentoException, match="No such entity"):
            await client.get_product_salable_quantity("UNKNOWN", 1)


@pytest.mark.anyio
async def test_products_methods() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/V1/products/SKU-1"):
            return httpx2.Response(200, json={"id": 1, "sku": "SKU-1", "name": "Widget"})
        if request.method == "GET" and path.endswith("/V1/products/MISSING"):
            return httpx2.Response(404, json={"message": "The product doesn't exist."})
        if request.method == "POST" and path.endswith("/V1/products"):
            payload = json.loads(request.content)
            assert payload == {"product": {"sku": "SKU-2", "name": "New"}, "saveOptions": True}
            return httpx2.Response(200, json={"id": 2, "sku": "SKU-2", "name": "New"})
        if request.method == "PUT" and path.endswith("/V1/products/SKU-2"):
            payload = json.loads(request.content)
            assert payload == {"product": {"name": "Updated"}}
            return httpx2.Response(200, json={"id": 2, "sku": "SKU-2", "name": "Updated"})
        if request.method == "DELETE" and path.endswith("/V1/products/SKU-2"):
            return httpx2.Response(200, json=True)
        if request.method == "DELETE" and path.endswith("/V1/products/MISSING-JSON"):
            return httpx2.Response(404, json={"message": "No such entity."})
        if request.method == "DELETE" and path.endswith("/V1/products/MISSING-PLAIN"):
            return httpx2.Response(404, text="Not Found")
        if request.method == "GET" and path.endswith("/V1/products/"):
            qs = parse_qs(request.url.query.decode())
            val = qs.get("searchCriteria[filter_groups][0][filters][0][value]", [""])[0]
            if val == "two":
                return httpx2.Response(200, json={"items": [{"id": 1, "sku": "A"}, {"id": 2, "sku": "B"}], "total_count": 2})
            return httpx2.Response(200, json={"items": [{"id": 1, "sku": "SKU-1"}], "total_count": 1})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    async with make_client(handler) as client:
        product = await client.get_product("SKU-1")
        assert product is not None
        assert product["sku"] == "SKU-1"
        assert await client.get_product("MISSING") is None
        assert await client.sku_exists("SKU-1") is True
        assert await client.sku_exists("MISSING") is False

        saved = await client.save_product({"sku": "SKU-2", "name": "New"}, save_options=True)
        assert saved["id"] == 2
        updated = await client.update_product("SKU-2", {"name": "Updated"})
        assert updated["name"] == "Updated"

        assert await client.delete_product("SKU-2") is True
        assert await client.delete_product("MISSING-JSON", skip_missing=True) is False
        assert await client.delete_product("MISSING-PLAIN", skip_missing=True) is False

        by_id = await client.get_product_by_id(1)
        assert by_id is not None
        assert by_id["sku"] == "SKU-1"

        query_two = magento.make_field_value_query("name", "two")
        with pytest.raises(MagentoAssertionError):
            await client.get_product_by_query(query_two, expect_one=True)

        first = await client.get_product_by_query(query_two, expect_one=False)
        assert first is not None
        assert first["sku"] == "A"


@pytest.mark.anyio
async def test_orders_and_prices() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/V1/orders"):
            qs = parse_qs(request.url.query.decode())
            if qs.get("searchCriteria[pageSize]") == ["1"] and "searchCriteria[currentPage]" not in qs:
                return httpx2.Response(200, json={"items": [], "total_count": 42})
            return httpx2.Response(200, json={
                "items": [
                    {"entity_id": 10, "increment_id": "2000000010", "status": "processing"},
                    {"entity_id": 11, "increment_id": "2000000011", "status": "processing"},
                ],
                "total_count": 2,
            })
        if request.method == "POST" and path.endswith("/V1/orders"):
            payload = json.loads(request.content)["entity"]
            return httpx2.Response(200, json=payload)
        if request.method == "POST" and path.endswith("/V1/products/base-prices-information"):
            return httpx2.Response(200, json=[
                {"sku": "W1", "price": 10.0, "store_id": 0},
                {"sku": "W1", "price": 12.0, "store_id": 1},
            ])
        if request.method == "POST" and path.endswith("/V1/products/special-price-information"):
            return httpx2.Response(200, json=[
                {"sku": "W1", "price": 8.0, "store_id": 0},
                {"sku": "W1", "price": 8.0, "store_id": 0},
                {"sku": "W1", "price": 9.0, "store_id": 1},
            ])
        if request.method == "POST" and path.endswith("/V1/products/tier-prices-information"):
            return httpx2.Response(200, json=[
                {"sku": "W1", "price": 7.5, "price_type": "fixed", "website_id": 0,
                 "customer_group": "ALL GROUPS", "quantity": 10},
            ])
        if request.method == "GET" and path.endswith("/V1/inventory/are-products-salable"):
            return httpx2.Response(200, json=[{"sku": "W1", "stock_id": 1, "salable": True}])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    async with make_client(handler, read_only=True) as client:
        assert await client.get_total_orders_count() == 42
        orders = [order async for order in client.get_orders(status="processing")]
        assert [o["increment_id"] for o in orders] == ["2000000010", "2000000011"]

        by_inc = await client.get_orders_by_increment_ids(["2000000010", "2000000011"])
        assert set(by_inc) == {"2000000010", "2000000011"}

        # Price read endpoints bypass read_only=True
        base_prices = await client.get_base_prices(["W1"], store_id=1)
        assert base_prices == [{"sku": "W1", "price": 12.0, "store_id": 1}]

        special_prices = await client.get_special_prices(["W1"], store_id=0, deduplicate=True)
        assert special_prices == [{"sku": "W1", "price": 8.0, "store_id": 0}]

        tier_prices = await client.get_tier_prices(["W1"])
        assert len(tier_prices) == 1
        assert tier_prices[0]["price"] == 7.5

        assert await client.are_products_salable([], 1) == []
        assert await client.are_products_salable(["W1"], 1) == [{"sku": "W1", "stock_id": 1, "salable": True}]

        with pytest.raises(AssertionError, match="read-only"):
            await client.save_tier_prices(tier_prices)
        with pytest.raises(AssertionError, match="read-only"):
            await client.set_order_status({"entity_id": 10, "increment_id": "2000000010"}, "complete")

    async with make_client(handler, read_only=False) as rw_client:
        updated = await rw_client.set_order_status(
            {"entity_id": 10, "increment_id": "2000000010"},
            "complete",
            external_order_id="EXT-1",
        )
        assert updated == {
            "entity_id": 10,
            "increment_id": "2000000010",
            "status": "complete",
            "ext_order_id": "EXT-1",
        }


@pytest.mark.anyio
async def test_paginated_offset_and_id_pagination() -> None:
    offset_pages_seen: list[int] = []
    id_values_seen: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        qs = parse_qs(request.url.query.decode())
        if request.url.path.endswith("/V1/offset"):
            assert qs["fields"] == ["items[sku],total_count"]
            page = int(qs["searchCriteria[currentPage]"][0])
            offset_pages_seen.append(page)
            if page == 1:
                return httpx2.Response(200, json={"items": [{"sku": "S1"}, {"sku": "S2"}], "total_count": 3})
            return httpx2.Response(200, json={"items": [{"sku": "S3"}], "total_count": 3})

        if request.url.path.endswith("/V1/id-paginated"):
            # Shift filter index when an existing filter is present
            filter_idx = 1 if qs.get("searchCriteria[filter_groups][0][filters][0][field]") == ["bar"] else 0
            assert qs[f"searchCriteria[filter_groups][0][filters][{filter_idx}][field]"] == ["foo"]
            assert qs[f"searchCriteria[filter_groups][0][filters][{filter_idx}][condition_type]"] == ["gt"]
            last_id = int(qs[f"searchCriteria[filter_groups][0][filters][{filter_idx}][value]"][0])
            id_values_seen.append(last_id)
            if last_id == 0:
                return httpx2.Response(200, json={"items": [{"foo": 1}, {"foo": 42}], "total_count": 3})
            return httpx2.Response(200, json={"items": [], "total_count": 3})

        if request.url.path.endswith("/V1/empty-php"):
            return httpx2.Response(200, json=[])

        raise AssertionError(f"Unexpected request: {request.url}")

    async with make_client(handler) as client:
        items = [item async for item in client.get_paginated("/V1/offset", page_size=2, fields="sku")]
        assert items == [{"sku": "S1"}, {"sku": "S2"}, {"sku": "S3"}]
        assert offset_pages_seen == [1, 2]

        limited = [item async for item in client.get_paginated("/V1/offset", page_size=2, limit=2, fields="sku")]
        assert limited == [{"sku": "S1"}, {"sku": "S2"}]

        zero = [item async for item in client.get_paginated("/V1/offset", limit=0)]
        assert zero == []

        empty = [item async for item in client.get_paginated("/V1/empty-php")]
        assert empty == []

        id_items = [
            item async for item in client.get_paginated("/V1/id-paginated", id_field="foo", id_pagination=True, limit=3)
        ]
        assert id_items == [{"foo": 1}, {"foo": 42}]
        assert id_values_seen == [0, 42]

        id_values_seen.clear()
        id_items_filtered = [
            item
            async for item in client.get_paginated(
                "/V1/id-paginated",
                id_field="foo",
                id_pagination=True,
                limit=3,
                query=magento.make_field_value_query("bar", 0, condition_type="gt"),
            )
        ]
        assert id_items_filtered == [{"foo": 1}, {"foo": 42}]
        assert id_values_seen == [0, 42]


@pytest.mark.anyio
async def test_async_batch_saver_and_product_batch_saver() -> None:
    sent_payloads: list[tuple[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "PUT"
        sent_payloads.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json={"bulk_uuid": "uuid-1"})

    async with make_client(handler, scope="toto") as client:
        saver = AsyncBatchSaver(client=client, api_path="/V1/test/bulk", batch_size=4)
        for n in range(15):
            await saver.add_item({"t": n})

        assert await saver.finalize() == {"sent_batches": 4, "sent_items": 15}
        assert await saver.send_batch() is None
        assert await saver.finalize() == {"sent_batches": 4, "sent_items": 15}

        assert [payload for _, payload in sent_payloads] == [
            [{"t": n} for n in range(4)],
            [{"t": n} for n in range(4, 8)],
            [{"t": n} for n in range(8, 12)],
            [{"t": n} for n in range(12, 15)],
        ]
        assert all(path == "/rest/toto/async/bulk/V1/test/bulk" for path, _ in sent_payloads)

        sent_payloads.clear()
        async with AsyncProductBatchSaver(client, batch_size=2) as product_saver:
            await product_saver.save_product({"sku": "A123"})
            await product_saver.save_product({"sku": "B456"})
            await product_saver.save_product({"sku": "C789"})

        assert product_saver._sent_batches == 2
        assert product_saver._sent_items == 3
        assert sent_payloads == [
            ("/rest/toto/async/bulk/V1/products/bySku", [{"product": {"sku": "A123"}}, {"product": {"sku": "B456"}}]),
            ("/rest/toto/async/bulk/V1/products/bySku", [{"product": {"sku": "C789"}}]),
        ]


@pytest.mark.anyio
async def test_async_batch_getter_and_product_batch_getter() -> None:
    async def dummy_getter(query: Any, limit: int) -> Any:
        assert limit == 2
        assert isinstance(query, dict)
        assert query["searchCriteria[filter_groups][0][filters][0][condition_type]"] == "in"
        assert query["searchCriteria[filter_groups][0][filters][0][field]"] == "my_field"
        values = [int(n) for n in query["searchCriteria[filter_groups][0][filters][0][value]"].split(",")]
        for value in values:
            yield value * 2

    bg = AsyncBatchGetter(dummy_getter, "my_field", range(10), batch_size=2)
    assert [item async for item in bg] == list(range(0, 20, 2))

    queries_seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        qs = parse_qs(request.url.query.decode())
        skus_csv = qs["searchCriteria[filter_groups][0][filters][0][value]"][0]
        queries_seen.append(skus_csv)
        items = [{"sku": sku} for sku in skus_csv.split(",")]
        return httpx2.Response(200, json={"items": items, "total_count": len(items)})

    async with make_client(handler) as client:
        empty_getter = AsyncProductBatchGetter(client, [])
        assert [p async for p in empty_getter] == []
        assert queries_seen == []

        getter = AsyncProductBatchGetter(client, ["SKU1", "SKU2"])
        products = [p async for p in getter]
        assert [p["sku"] for p in products] == ["SKU1", "SKU2"]
        assert queries_seen == ["SKU1,SKU2"]


def test_missing_async_extra_raises_helpful_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "httpx2":
            raise ModuleNotFoundError("No module named 'httpx2'", name="httpx2")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "magento.async_client", raising=False)
    monkeypatch.delitem(sys.modules, "httpx2", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)

    with pytest.raises(ImportError, match=r"pymagento\[async\]"):
        magento.__getattr__("AsyncMagento")

    with pytest.raises(AttributeError):
        magento.__getattr__("DoesNotExist")
