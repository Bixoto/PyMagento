import sys
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from typing import Any, Generic, TypeVar

from api_session import JSONDict

from .async_client import AsyncMagento
from .batches import BATCH_SIZE
from .queries import make_field_value_query
from .types import MagentoEntity, Product

if sys.version_info >= (3, 11):
    from typing import Self
else:
    # noinspection PyUnreachableCode
    from typing_extensions import Self

__all__ = (
    "AsyncBatchSaver",
    "AsyncProductBatchSaver",
    "AsyncBatchGetter",
    "AsyncProductBatchGetter",
)


class AsyncBatchSaver:
    """Base class to create async context managers for asynchronous batches."""

    def __init__(self, client: AsyncMagento, api_path: str, batch_size: int = BATCH_SIZE):
        self.client = client
        self.path = api_path
        self.batch_size = batch_size
        self._batch: list[MagentoEntity] = []
        # some stats
        self._sent_batches = 0
        self._sent_items = 0

    async def add_item(self, item_data: MagentoEntity) -> None:
        """Add an item to the current batch. If it makes the batch large enough, it’s sent to the API and a new empty
        batch is created.
        """
        self._batch.append(item_data)
        if len(self._batch) >= self.batch_size:
            await self.send_batch()

    async def send_batch(self) -> JSONDict | None:
        """Send the current pending batch (if any) and return the response from the Magento API."""
        if not self._batch:
            return None

        resp = await self._put_batch()
        self._sent_items += len(self._batch)
        self._sent_batches += 1
        self._batch = []
        return resp

    async def _put_batch(self) -> JSONDict:  # pragma: nocover
        res: JSONDict = await self.client.put_json_api(self.path, json=self._batch, async_bulk=True)
        return res

    async def finalize(self) -> dict[str, int]:
        """Send the last pending batch (if any). This doesn’t need to be called when the object is used as an async
        context manager.

        :return: a dictionary with the total number of batches and items
        """
        await self.send_batch()
        return {
            "sent_batches": self._sent_batches,
            "sent_items": self._sent_items,
        }

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.finalize()


class AsyncProductBatchSaver(AsyncBatchSaver):
    """Async context manager to add products to an asynchronous batch job.

        >>> async with AsyncProductBatchSaver(client) as p:
        ...     for product_data in ...:
        ...         await p.save_product(product_data)
    """

    def __init__(self, client: AsyncMagento, batch_size: int = BATCH_SIZE):
        super().__init__(client, "/V1/products/bySku", batch_size=batch_size)

    async def save_product(self, product_data: MagentoEntity) -> None:
        """Add a product to the batch."""
        await self.add_item({"product": product_data})


T = TypeVar("T")


class AsyncBatchGetter(Generic[T]):
    """Base class to create async generators of Magento items that can be retrieved from the API using queries.
    This retrieves items in batches but can be iterated on like any async iterator.
    """

    def __init__(self, getter: Callable[..., AsyncIterable[T]], key_field: str, keys: Iterable[Any],
                 batch_size: int = 50):
        self.batch_size = batch_size
        self.getter = getter
        self.key_field = key_field
        self.keys = keys
        self._batch: list[str] = []

    async def _get_batch(self) -> AsyncIterator[T]:
        if not self._batch:
            return

        in_ = ",".join(self._batch)
        q = make_field_value_query(field=self.key_field, value=in_, condition_type="in")
        async for item in self.getter(query=q, limit=len(self._batch)):
            yield item

        self._batch = []

    async def __aiter__(self) -> AsyncIterator[T]:
        for key in self.keys:
            self._batch.append(str(key))
            if len(self._batch) < self.batch_size:
                continue

            async for item in self._get_batch():
                yield item

        async for item in self._get_batch():
            yield item


class AsyncProductBatchGetter(AsyncBatchGetter[Product]):
    """Get a bunch of products from an iterable of SKUs:

        >>> products = AsyncProductBatchGetter(AsyncMagento(), ["sku1", "sku2", ...])
        >>> async for product in products:
        ...     print(product)
    """

    def __init__(self, client: AsyncMagento, skus: Iterable[str]):
        super().__init__(client.get_products, "sku", skus)
