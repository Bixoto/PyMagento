import asyncio
import warnings
from collections.abc import AsyncIterator, Iterable, Sequence
from os import environ
from typing import Any, Literal, cast

import httpx2
from api_session import AsyncAPISession, escape_path

from ._helpers import (
    DEFAULT_PAGE_SIZE,
    RETRY_SLEEP_SECONDS,
    add_fields_to_params,
    build_categories_query,
    build_invoice_payload,
    build_move_category_payload,
    build_order_status_payload,
    build_page_query,
    build_product_payload,
    build_source_items_query,
    extract_item_id,
    extract_magento_error,
    extract_paginated_items,
    filter_base_prices,
    filter_special_prices,
    make_full_path,
    prepare_attribute_payload,
    prepare_pagination,
    resolve_client_config,
    unwrap_ship_order_response,
)
from .exceptions import MagentoAssertionError, MagentoException
from .queries import Query, make_field_value_query, make_search_query
from .types import (
    Address,
    Attribute,
    AttributeOption,
    AttributeSet,
    BasePrice,
    Cart,
    Category,
    CategoryProduct,
    Customer,
    DeleteCouponsResponseDict,
    MagentoEntity,
    MediaGalleryEntry,
    Order,
    OrderItem,
    PathId,
    PriceUpdateResultDict,
    Product,
    ProductSalability,
    ShipmentTrack,
    Sku,
    SourceItem,
    SourceItemIn,
    StockItem,
    StockStatus,
    TierPrice,
)

__all__ = (
    "AsyncMagento",
)


def raise_for_response(response: httpx2.Response) -> None:
    """Equivalent of `httpx2.Response.raise_for_status` with some Magento specifics."""
    if response.is_success:
        return

    error = extract_magento_error(response)
    if error is not None:
        raise error

    response.raise_for_status()


class AsyncMagento(AsyncAPISession):
    """Async client for the Magento API."""

    PAGE_SIZE = DEFAULT_PAGE_SIZE
    """
    Default batch size for paginated requests.
    Note Magento supports hard limits on this:
      https://developer.adobe.com/commerce/webapi/get-started/api-security/
    """

    def __init__(self,
                 token: str | None = None,
                 base_url: str | None = None,
                 scope: str | None = None,
                 read_only: bool = False,
                 user_agent: str | None = None,
                 *,
                 batch_page_size: int | None = None,
                 **kwargs: Any):
        """Create an async Magento client instance. All arguments are optional and fall back on environment variables
        named ``PYMAGENTO_ + argument.upper()`` (``PYMAGENTO_TOKEN``, ``PYMAGENTO_BASE_URL``, etc.).
        The ``token`` and ``base_url`` **must** be given either as arguments or environment variables.

        :param token: API integration token
        :param base_url: Base URL of the Magento instance
        :param scope: API scope. Default on ``PYMAGENTO_SCOPE`` if set, or ``"all"``. Note this scope is mostly useless,
            see https://github.com/magento/magento2/issues/15461#issuecomment-1157935732.
        :param batch_page_size: If set, override the default page size used for batch queries.
        :param read_only: If True, raise on calls that write data, such as `POST`, `PUT`, `DELETE`.
        :param user_agent: User-Agent
        """
        token, base_url, scope, user_agent = resolve_client_config(
            token=token,
            base_url=base_url,
            scope=scope,
            user_agent=user_agent,
            env=environ,
        )

        # Redirects shouldn't happen on the API. If they do, raise a clear error so we can debug
        kwargs.setdefault("max_redirects", 0)

        super().__init__(base_url=base_url, user_agent=user_agent, read_only=read_only, **kwargs)

        if batch_page_size is not None:
            self.PAGE_SIZE = batch_page_size

        self.scope = scope
        self.headers["Authorization"] = f"Bearer {token}"

    # Addresses
    # =========

    async def delete_customer_address(self, address_id: int, **kwargs: Any) -> bool:
        """Delete a customer address by ID."""
        deleted: bool = await self.delete_json_api(f"/V1/addresses/{escape_path(address_id)}", **kwargs)
        return deleted

    # Apple Pay
    # =========

    async def get_apple_pay_auth(self, **kwargs: Any) -> MagentoEntity:
        """Return details required to be able to submit a payment with Apple Pay.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/applepayauth/#operation/GetV1ApplepayAuth
        """
        auth: MagentoEntity = await self.get_json_api("/V1/applepay/auth", **kwargs)
        return auth

    # Attributes
    # ==========

    async def save_attribute(self, attribute: MagentoEntity, *, with_defaults: bool = True, **kwargs: Any) \
            -> Attribute:
        """Save an attribute."""
        attribute = prepare_attribute_payload(attribute, with_defaults=with_defaults)

        saved_attribute: Attribute = await self.post_json_api("/V1/products/attributes", json={"attribute": attribute},
                                                              **kwargs)
        return saved_attribute

    async def delete_attribute(self, attribute_code: str, **kwargs: Any) -> bool:
        """Delete an attribute."""
        ok: bool = await self.delete_json_api(f"/V1/products/attributes/{escape_path(attribute_code)}", **kwargs)
        return ok

    # Attribute Sets
    # ==============

    def get_attribute_sets(self, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[AttributeSet]:
        """Get all attribute sets (async generator)."""
        return self.get_paginated("/V1/eav/attribute-sets/list", query=query, limit=limit, **kwargs)

    async def get_attribute_set_attributes(self, attribute_set_id: int, **kwargs: Any) -> list[Attribute]:
        """Get all attributes for the given attribute set id."""
        attributes: list[Attribute] = await self.get_json_api(
            f"/V1/products/attribute-sets/{escape_path(attribute_set_id)}/attributes",
            **kwargs)
        return attributes

    async def assign_attribute_set_attribute(self, attribute_set_id: int, attribute_group_id: int, attribute_code: str,
                                             sort_order: int = 0, **kwargs: Any) -> int:
        """Assign an attribute to an attribute set.

        https://adobe-commerce.redoc.ly/2.4.8-admin/tag/productsattribute-setsattributes#operation/PostV1ProductsAttributesetsAttributes

        :param attribute_set_id: ID of the attribute set.
        :param attribute_group_id: ID of the attribute group. It must be in the attribute set.
        :param attribute_code: Code of the attribute to add in that attribute group and so in that attribute set.
        :param sort_order:
        :param kwargs:
        :return:
        """
        res: int = await self.post_json_api("/V1/products/attribute-sets/attributes", json={
            "attributeCode": attribute_code,
            "attributeGroupId": attribute_group_id,
            "attributeSetId": attribute_set_id,
            "sortOrder": sort_order,
        }, **kwargs)
        return res

    async def remove_attribute_set_attribute(self, attribute_set_id: int, attribute_code: str, **kwargs: Any) -> bool:
        """Remove an attribute from an attribute set."""
        path = f"/V1/products/attribute-sets/{escape_path(attribute_set_id)}/attributes/{escape_path(attribute_code)}"
        ok: bool = await self.delete_json_api(path, **kwargs)
        return ok

    # Bulk Operations
    # ===============

    def get_bulk_operations(self, *, query: Query = None, limit: int = -1, **kwargs: Any) \
            -> AsyncIterator[MagentoEntity]:
        """List the bulk operation items.

        https://adobe-commerce.redoc.ly/2.4.8-admin/tag/bulk#operation/GetV1Bulk
        """
        return self.get_paginated("/V1/bulk", query=query, limit=limit, **kwargs)

    async def get_bulk_status(self, bulk_uuid: str, none_on_404: bool = False, **kwargs: Any) -> MagentoEntity:
        """Get the status of an async/bulk operation."""
        status: MagentoEntity = await self.get_json_api(f"/V1/bulk/{escape_path(bulk_uuid)}/status",
                                                        none_on_404=none_on_404,
                                                        none_on_empty=False,
                                                        **kwargs)
        return status

    async def get_bulk_detailed_status(self, bulk_uuid: str, **kwargs: Any) -> MagentoEntity:
        """Get the detailed status of an async/bulk operation."""
        status: MagentoEntity = await self.get_json_api(f"/V1/bulk/{escape_path(bulk_uuid)}/detailed-status", **kwargs)
        return status

    async def get_bulk_operation_status_count(self, bulk_uuid: str, status: int, **kwargs: Any) -> int:
        """Get operations count by bulk UUID and status."""
        count: int = await self.get_json_api(f"/V1/bulk/{escape_path(bulk_uuid)}/operation-status/{status}", **kwargs)
        return count

    # Carts
    # =====

    async def get_cart(self, cart_id: PathId, **kwargs: Any) -> Cart:
        """Get a cart."""
        cart: Cart = await self.get_json_api(f"/V1/carts/{escape_path(cart_id)}", **kwargs)
        return cart

    def get_carts(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[Cart]:
        """Get all carts (async generator)."""
        return self.get_paginated("/V1/carts/search", query=query, limit=limit, **kwargs)

    # Categories
    # ==========

    def get_categories(self, query: Query = None, path_prefix: str | None = None, limit: int = -1, **kwargs: Any) \
            -> AsyncIterator[Category]:
        """Yield all categories.

        :param path_prefix: Optional path prefix for the categories.
          Example: ``"1/2"`` for all categories whose path is ``"1/2/..."``, including ``"1/2"`` itself.
          Use ``"1/2/"`` to exclude ``"1/2"`` from the returned categories.
        :param query: Optional query. This overrides ``path_prefix``.
        :param limit: Optional limit
        """
        query = build_categories_query(query, path_prefix)

        # noinspection PyInvalidCast
        return cast(AsyncIterator[Category],
                    self.get_paginated("/V1/categories/list", query=query, limit=limit, **kwargs))

    async def get_category(self, category_id: PathId, **kwargs: Any) -> Category | None:
        """Return a category given its id."""
        category: Category | None = await self.get_json_api(f"/V1/categories/{category_id}", **kwargs)
        return category

    async def get_category_by_name(self, name: str, *, assert_one: bool = False, **kwargs: Any) -> Category | None:
        """Return the first category with the given name.

        :param name: Exact name of the category
        :param assert_one: If True, assert that either none or exactly one category matches this name
        :return:
        """
        limit = 2 if assert_one else 1
        categories = [
            category
            async for category in self.get_categories(make_field_value_query("name", name), limit=limit, **kwargs)
        ]

        if categories:
            if assert_one:
                assert len(categories) == 1, f"There should not be more than one category with the name {repr(name)}"

            return categories[0]

        return None

    async def update_category(self, category_id: PathId, category_data: Category | dict[str, Any],
                              **kwargs: Any) -> Category:
        """Update a category.

        :param category_id:
        :param category_data: (partial) category data to update
        :return: updated category
        """
        category: Category = await self.put_json_api(f"/V1/categories/{escape_path(category_id)}",
                                                     json={"category": category_data}, throw=True,
                                                     **kwargs)
        return category

    async def create_category(self, category: Category | dict[str, Any], **kwargs: Any) -> Category:
        """Create a new category and return it."""
        created_category: Category = await self.post_json_api("/V1/categories", json={"category": category}, **kwargs)
        return created_category

    async def remove_category(self, category_id: PathId, **kwargs: Any) -> bool:
        """Remove a category.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/categoriescategoryId/#operation/DeleteV1CategoriesCategoryId
        """
        ok: bool = await self.delete_json_api(f"/V1/categories/{escape_path(category_id)}", **kwargs)
        return ok

    def get_child_categories(self, category_id: int, **kwargs: Any) -> AsyncIterator[Category]:
        """Yield categories whose parent ID is the given ``category_id``."""
        return self.get_categories(
            query=make_field_value_query("parent_id", category_id),
            **kwargs,
        )

    async def move_category(self, category_id: PathId, parent_id: int, *, after_id: int | None = None, **kwargs: Any) \
            -> bool:
        """Move a category under a new parent.

        :param category_id: ID of the category to move
        :param parent_id: ID of the new parent of the category
        :param after_id: Optional ID of an existing child category
        :return: ``True``
        """
        params = build_move_category_payload(parent_id, after_id=after_id)

        ok: bool = await self.put_json_api(f"/V1/categories/{escape_path(category_id)}/move", json=params, **kwargs)
        return ok

    # Category products
    # -----------------

    async def get_category_products(self, category_id: PathId, **kwargs: Any) -> list[CategoryProduct]:
        """Get products assigned to a category.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/categoriescategoryIdproducts#operation/GetV1CategoriesCategoryIdProducts

        Example:

            {'sku': 'MYSKU123', 'position': 2, 'category_id': '17'}
        """
        products: list[CategoryProduct] = await self.get_json_api(f"/V1/categories/{escape_path(category_id)}/products",
                                                                  **kwargs)
        return products

    async def add_product_to_category(self, category_id: PathId, product_link: MagentoEntity, **kwargs: Any) -> bool:
        """Assign a product to a category.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/categoriescategoryIdproducts/#operation/PostV1CategoriesCategoryIdProducts

        :param category_id: ID of the category
        :param product_link: product link. See the Adobe Commerce documentation for the format.
        """
        ok: bool = await self.post_json_api(f"/V1/categories/{escape_path(category_id)}/products",
                                            json={"productLink": product_link},
                                            **kwargs)
        return ok

    async def remove_product_from_category(self, category_id: PathId, sku: Sku, **kwargs: Any) -> bool:
        """Remove a product from a category.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/categoriescategoryIdproductssku/#operation/DeleteV1CategoriesCategoryIdProductsSku

        :param category_id: ID of the category
        :param sku: SKU of the product
        """
        ok: bool = await self.delete_json_api(f"/V1/categories/{escape_path(category_id)}/products/{escape_path(sku)}",
                                              **kwargs)
        return ok

    async def async_add_products_to_categories(self, category_product_links: Iterable[dict[str, Any]], **kwargs: Any) \
            -> MagentoEntity:
        """Asynchronously add products to categories."""
        res: MagentoEntity = await self.post_json_api(
            "/V1/categories/byCategoryId/products",
            json=[{"productLink": category_product_link}
                  for category_product_link in category_product_links],
            async_bulk=True,
            throw=True,
            **kwargs,
        )
        return res

    async def async_remove_products_from_categories(self, category_ids_skus: Iterable[tuple[int, str]], **kwargs: Any) \
            -> MagentoEntity:
        """Asynchronously remove products from categories.

        :param category_ids_skus: Pairs of (category_id, sku).
        """
        res: MagentoEntity = await self.delete_json_api(
            "/V1/categories/byCategoryId/products/bySku",
            json=[{"categoryId": category_id, "sku": sku}
                  for category_id, sku in category_ids_skus],
            async_bulk=True,
            throw=True,
            **kwargs,
        )
        return res

    # CMS
    # ===

    def get_cms_pages(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all CMS pages (async generator)."""
        return self.get_paginated("/V1/cmsPage/search", query=query, limit=limit, **kwargs)

    def get_cms_blocks(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all CMS blocks (async generator)."""
        return self.get_paginated("/V1/cmsBlock/search", query=query, limit=limit, **kwargs)

    async def get_cms_block(self, block_id: str, **kwargs: Any) -> MagentoEntity:
        """Get a single CMS block."""
        block: MagentoEntity = await self.get_json_api(f"/V1/cmsBlock/{escape_path(block_id)}", **kwargs)
        return block

    async def delete_cms_block(self, block_id: str, **kwargs: Any) -> bool:
        """Delete a CMS block by ID."""
        ok: bool = await self.delete_json_api(f"/V1/cmsBlock/{escape_path(block_id)}", **kwargs)
        return ok

    # Countries
    # =========

    async def get_countries(self, **kwargs: Any) -> list[MagentoEntity]:
        """Get all countries and regions information for the store.

        https://adobe-commerce.redoc.ly/2.4.7-admin/tag/directorycountries
        """
        countries: list[MagentoEntity] = await self.get_json_api("/V1/directory/countries", **kwargs)
        return countries

    async def get_country(self, country_id: int, **kwargs: Any) -> MagentoEntity:
        """Get information about a single country or region for the store.

        https://adobe-commerce.redoc.ly/2.4.7-admin/tag/directorycountriescountryId
        """
        country: MagentoEntity = await self.get_json_api(f"/V1/directory/countries/{escape_path(country_id)}", **kwargs)
        return country

    # Coupons
    # =======

    async def create_coupon(self, coupon: MagentoEntity, **kwargs: Any) -> MagentoEntity:
        """Create a coupon."""
        created_coupon: MagentoEntity = await self.post_json_api("/V1/coupons", json={"coupon": coupon}, **kwargs)
        return created_coupon

    async def update_coupon(self, coupon_id: int, coupon: MagentoEntity, **kwargs: Any) -> MagentoEntity:
        """Update a coupon."""
        updated_coupon: MagentoEntity = await self.put_json_api(f"/V1/coupons/{escape_path(coupon_id)}",
                                                                json={"coupon": coupon}, **kwargs)
        return updated_coupon

    def get_coupons(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all coupons (async generator)."""
        return self.get_paginated("/V1/coupons/search", query=query, limit=limit, **kwargs)

    async def get_coupon(self, coupon_id: int, **kwargs: Any) -> MagentoEntity:
        """Get a coupon by ID."""
        coupon: MagentoEntity = await self.get_json_api(f"/V1/coupons/{escape_path(coupon_id)}", **kwargs)
        return coupon

    async def delete_coupon(self, coupon_id: int, **kwargs: Any) -> bool:
        """Delete a coupon by ID."""
        ok: bool = await self.delete_json_api(f"/V1/coupons/{escape_path(coupon_id)}", **kwargs)
        return ok

    async def delete_coupons(self, coupon_ids: Iterable[int], *, ignore_invalid_coupons: bool = True, **kwargs: Any) \
            -> DeleteCouponsResponseDict:
        """Delete multiple coupons by ID.

        https://adobe-commerce.redoc.ly/2.4.8-admin/tag/couponsdeleteByIds
        """
        resp: DeleteCouponsResponseDict = await self.post_json_api("/V1/coupons/deleteByIds", json={
            "ids": list(coupon_ids),
            "ignoreInvalidCoupons": ignore_invalid_coupons,
        }, **kwargs)
        return resp

    async def delete_coupons_by_codes(self, coupon_codes: Iterable[str], *, ignore_invalid_coupons: bool = True,
                                      **kwargs: Any) -> Any:
        """Delete multiple coupons by code."""
        return await self.post_json_api("/V1/coupons/deleteByCodes", json={
            "codes": list(coupon_codes),
            "ignoreInvalidCoupons": ignore_invalid_coupons,
        }, **kwargs)

    # Customers
    # =========

    def get_customers(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[Customer]:
        """Get all customers (async generator)."""
        # noinspection PyInvalidCast
        return cast(AsyncIterator[Customer],
                    self.get_paginated("/V1/customers/search", query=query, limit=limit, **kwargs))

    async def get_customer(self, customer_id: int | Literal["me"], *,
                           none_on_404: bool = False,
                           none_on_empty: bool = False,
                           **kwargs: Any) -> Customer:
        """Return a single customer.

        :param customer_id: Either a customer ID or the string `"me"`.
        :param none_on_404:
        :param none_on_empty:
        """
        customer: Customer = await self.get_json_api(f"/V1/customers/{escape_path(customer_id)}",
                                                     none_on_404=none_on_404,
                                                     none_on_empty=none_on_empty,
                                                     **kwargs)
        return customer

    async def get_current_customer(self, **kwargs: Any) -> Customer:
        """Return the current customer."""
        return await self.get_customer("me", **kwargs)

    async def activate_current_customer(self, confirmation_key: str, **kwargs: Any) -> Customer:
        """Activate a customer account using a key that was sent in a confirmation email.

        https://adobe-commerce.redoc.ly/2.4.7-admin/tag/customersmeactivate/

        :param confirmation_key: Key from the confirmation email.
        :return: Customer
        """
        customer: Customer = await self.put_json_api("/V1/customers/me/activate",
                                                     json={"confirmationKey": confirmation_key},
                                                     **kwargs)
        return customer

    async def change_current_customer_password(self, current_password: str, new_password: str, **kwargs: Any) -> bool:
        """Change customer password.

        https://adobe-commerce.redoc.ly/2.4.7-admin/tag/customersmepassword#operation/PutV1CustomersMePassword
        """
        ok: bool = await self.put_json_api("/V1/customers/me/password",
                                           json={"currentPassword": current_password, "newPassword": new_password},
                                           **kwargs)
        return ok

    # Customer groups
    # ---------------

    def get_customer_groups(self, *, query: Query = None, limit: int = -1, **kwargs: Any) \
            -> AsyncIterator[MagentoEntity]:
        """Get all customer groups (async generator)."""
        return self.get_paginated("/V1/customerGroups/search", query=query, limit=limit, **kwargs)

    # Invoices
    # ========

    async def create_order_invoice(self, order_id: PathId, payload: dict[str, Any] | None = None, notify: bool = True,
                                   **kwargs: Any) -> str:
        """Create an invoice for an order.

        See:
          * https://developer.adobe.com/commerce/webapi/rest/tutorials/orders/order-create-invoice/
          * https://www.rakeshjesadiya.com/create-invoice-using-rest-api-magento-2/

        :param order_id: Order id.
        :param payload: Payload to send to the API.
        :param notify: If True (default), notify the client. This is equivalent to ``payload={"notify": True}``.
        :return: Invoice ID, as a number in a string
        """
        payload = build_invoice_payload(payload, notify)

        invoice_id: str = await self.post_json_api(f"/V1/order/{escape_path(order_id)}/invoice", json=payload, **kwargs)
        return invoice_id

    async def get_invoice(self, invoice_id: int, *,
                          none_on_404: bool = False,
                          none_on_empty: bool = False,
                          **kwargs: Any) -> MagentoEntity:
        """Get an invoice by ID."""
        invoice: MagentoEntity = await self.get_json_api(f"/V1/invoices/{escape_path(invoice_id)}",
                                                         none_on_404=none_on_404,
                                                         none_on_empty=none_on_empty,
                                                         **kwargs)
        return invoice

    async def get_invoice_by_increment_id(self, increment_id: str) -> MagentoEntity | None:
        """Get an invoice by increment ID."""
        query = make_field_value_query("increment_id", increment_id)
        async for invoice in self.get_invoices(query=query, limit=1):
            return invoice
        return None

    def get_invoices(self, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all invoices (async generator)."""
        return self.get_paginated("/V1/invoices", query=query, limit=limit, **kwargs)

    def get_order_invoices(self, order_id: int | str) -> AsyncIterator[MagentoEntity]:
        """Get invoices for the given order id."""
        return self.get_invoices(query=make_field_value_query("order_id", order_id))

    # Orders
    # ======

    def get_orders(self, *,
                   status: str | None = None,
                   status_condition_type: str | None = None,
                   limit: int = -1,
                   query: Query = None,
                   retry: int = 0,
                   **kwargs: Any) -> AsyncIterator[Order]:
        """Return an async generator of all orders with this status up to the limit.

        :param status: Order status, e.g. "awaiting_shipping". This overrides ``query``.
        :param status_condition_type: Condition type to use for the status. The default is "eq".
          This has no effect if ``status`` is not given.
        :param limit: Maximum number of orders to yield (default: no limit).
        :param query: Optional query.
        :param retry: Max retries count
        :return: Async generator of orders
        """
        if status is not None:
            query = make_field_value_query("status", status, condition_type=status_condition_type)

        # noinspection PyInvalidCast
        return cast(AsyncIterator[Order],
                    self.get_paginated("/V1/orders", query=query, limit=limit, retry=retry, **kwargs))

    async def get_last_orders(self, limit: int = 10) -> list[Order]:
        """Return a list of the last orders (default: 10)."""
        query = make_search_query([], sort_orders=[("increment_id", "DESC")])
        return [order async for order in self.get_orders(query=query, limit=limit)]

    async def get_orders_by_increment_ids(self, increment_ids: Iterable[str]) -> dict[str, Order]:
        """Get multiple orders from an iterable of increment IDs. Return a dict of increment ID -> order."""
        query = make_search_query([
            [("increment_id", ",".join(increment_ids), "in")]
        ])
        return {
            order["increment_id"]: order
            async for order in self.get_orders(query=query)
        }

    async def get_total_orders_count(self) -> int:
        """Return the total number of orders."""
        response = await self.get_json_api("/V1/orders", params={"searchCriteria[pageSize]": 1})
        total_count = response["total_count"]
        assert isinstance(total_count, int)
        return total_count

    async def get_order_item(self, order_item_id: int, **kwargs: Any) -> OrderItem:
        """Return a single order item."""
        order_item: OrderItem = await self.get_json_api(f"/V1/orders/items/{escape_path(order_item_id)}", **kwargs)
        return order_item

    def get_orders_items(self, *, sku: str | None = None, query: Query = None, limit: int = -1, **kwargs: Any) \
            -> AsyncIterator[OrderItem]:
        """Return orders items.

        :param sku: Filter orders items on SKU. This is a shortcut for ``query=make_field_value_query("sku", sku)``.
        :param query: Optional query. This takes precedence over ``sku``.
        :param limit:
        :return:
        """
        if query is None and sku is not None:
            query = make_field_value_query("sku", sku)

        # noinspection PyInvalidCast
        return cast(AsyncIterator[OrderItem],
                    self.get_paginated("/V1/orders/items", query=query, limit=limit, **kwargs))

    async def get_order(self, order_id: str | int, *,
                        none_on_404: bool = False,
                        none_on_empty: bool = False,
                        **kwargs: Any) -> Order:
        """Get an order given its entity id."""
        order: Order = await self.get_json_api(f"/V1/orders/{order_id}",
                                               none_on_404=none_on_404,
                                               none_on_empty=none_on_empty,
                                               **kwargs)
        return order

    async def get_order_by_increment_id(self, increment_id: str, **kwargs: Any) -> Order | None:
        """Get an order given its increment id. Return ``None`` if the order doesn’t exist."""
        query = make_field_value_query("increment_id", increment_id)
        async for order in self.get_orders(query=query, limit=1, **kwargs):
            return order
        return None

    async def hold_order(self, order_id: str | int, **kwargs: Any) -> bool:
        """Hold an order. This is the opposite of ``unhold_order``.

        :param order_id: Order id (not increment id)
        """
        ok: bool = await self.post_json_api(f"/V1/orders/{escape_path(order_id)}/hold", **kwargs)
        return ok

    async def unhold_order(self, order_id: str | int, **kwargs: Any) -> bool:
        """Un-hold an order. This is the opposite of ``hold_order``.

        :param order_id: Order id (not increment id)
        """
        ok: bool = await self.post_json_api(f"/V1/orders/{escape_path(order_id)}/unhold", **kwargs)
        return ok

    async def save_order(self, order: Order | dict[str, Any], **kwargs: Any) -> Order:
        """Save an order."""
        saved_order: Order = await self.post_json_api("/V1/orders", json={"entity": order}, **kwargs)
        return saved_order

    async def save_order_address(self, address: Address | dict[str, Any], **kwargs: Any) -> Address:
        """Save an order address."""
        saved_address: Address = await self.put_json_api(
            f"/V1/orders/{escape_path(address['parent_id'])}",
            json={"entity": address},
            **kwargs,
        )
        return saved_address

    async def set_order_status(self, order: Order | dict[str, Any], status: str, *,
                               external_order_id: str | None = None,
                               **kwargs: Any) -> Order:
        """Change the status of an order and optionally set its ``ext_order_id``. This is a convenient wrapper around
        ``save_order``.
        Note it does not check if orders are on hold before, and may result in invalid states where an order has a state
        'holded' and a status that's not 'holded'.

        :param order: Order payload
        :param status: New status
        :param external_order_id: Optional external order id
        :return:
        """
        payload = build_order_status_payload(order, status, external_order_id=external_order_id)
        return await self.save_order(payload, **kwargs)

    # Credit Memos
    # ============

    def get_credit_memos(self, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all credit memos (async generator)."""
        return self.get_paginated("/V1/creditmemos", query=query, limit=limit, **kwargs)

    # Prices
    # ======

    # Base Prices
    # -----------

    async def get_base_prices(self, skus: Sequence[Sku], *, store_id: int | None = None, **kwargs: Any) \
            -> list[BasePrice]:
        """Get base prices for a sequence of SKUs.

        :param skus:
        :param store_id: Filter by store ID.
          This is done on the response as Magento doesn’t support this filter in the REST API.
        :param kwargs:
        :return:
        """
        prices: list[BasePrice] = await self.post_json_api("/V1/products/base-prices-information",
                                                           json={"skus": skus}, bypass_read_only=True, **kwargs)

        return filter_base_prices(prices, store_id=store_id)

    async def save_base_prices(self, prices: Sequence[BasePrice], **kwargs: Any) -> list[PriceUpdateResultDict]:
        # noinspection PyTypeChecker
        """Save base prices.

        Example:

            >>> await self.save_base_prices([{"price": 3.14, "sku": "W1033", "store_id": 0}])

        :param prices: Base prices to save.
        :return: A list of errors (if any)
        """
        saved_prices: list[PriceUpdateResultDict] = await self.post_json_api("/V1/products/base-prices",
                                                                             json={"prices": prices}, **kwargs)
        return saved_prices

    # Special Prices
    # --------------

    async def get_special_prices(self, skus: Sequence[Sku], *, store_id: int | None = None,
                                 deduplicate: bool = True,
                                 **kwargs: Any) -> list[MagentoEntity]:
        """Get special prices for a sequence of SKUs.

        :param skus:
        :param store_id: Filter by store ID.
          This is done on the response as Magento doesn’t support this filter in the REST API.
        :param deduplicate: If True (default), remove duplicated prices.
        :param kwargs:
        :return:
        """
        special_prices: list[MagentoEntity] = await self.post_json_api(
            "/V1/products/special-price-information",
            json={"skus": skus},
            bypass_read_only=True,
            **kwargs,
        )
        return filter_special_prices(special_prices, store_id=store_id, deduplicate=deduplicate)

    async def save_special_prices(self, special_prices: Sequence[MagentoEntity], **kwargs: Any) \
            -> list[PriceUpdateResultDict]:
        """Save a sequence of special prices.

        Example:
            >>> price_from = "2025-01-01 00:00:00"
            >>> price_to = "2025-01-31 23:59:59"
            >>> special_price = {"store_id": 0, "sku": "W1033", "price": 2.99, \
                                 "price_from": price_from, "price_to": price_to}
            >>> await self.save_special_prices([special_price])

        :param special_prices: Special prices to save.
        :return: A list of errors (if any)
        """
        errors: list[PriceUpdateResultDict] = await self.post_json_api("/V1/products/special-price",
                                                                       json={"prices": special_prices},
                                                                       **kwargs)
        return errors

    async def delete_special_prices(self, special_prices: Sequence[MagentoEntity], **kwargs: Any) \
            -> list[PriceUpdateResultDict]:
        """Delete a sequence of special prices."""
        ret: list[PriceUpdateResultDict] = await self.post_json_api("/V1/products/special-price-delete",
                                                                    json={"prices": special_prices},
                                                                    **kwargs)
        return ret

    async def delete_special_prices_by_sku(self, skus: Sequence[Sku], *, store_id: int | None = None,
                                           **kwargs: Any) -> list[PriceUpdateResultDict]:
        """Equivalent of ``delete_special_prices(get_special_prices(skus))``."""
        special_prices = await self.get_special_prices(skus, store_id=store_id, **kwargs)
        return await self.delete_special_prices(special_prices, **kwargs)

    # Tier Prices
    # -----------

    async def get_tier_prices(self, skus: Sequence[Sku], **kwargs: Any) -> list[TierPrice]:
        """Get tier prices for a sequence of SKUs.

        Example:

            >>> await self.get_tier_prices(["W1033", "W1034"])

        :param skus:
        :param kwargs:
        :return:
        """
        prices: list[TierPrice] = await self.post_json_api("/V1/products/tier-prices-information",
                                                           json={"skus": skus}, bypass_read_only=True, **kwargs)
        return prices

    async def save_tier_prices(self, prices: Sequence[TierPrice], **kwargs: Any) -> list[PriceUpdateResultDict]:
        """Add or update tier prices. Existing tier prices that are not in ``prices`` are left untouched.

        Example:

            >>> await self.save_tier_prices([{"price": 2.99, "price_type": "fixed", "website_id": 0, "sku": "W1033", \
                                              "customer_group": "ALL GROUPS", "quantity": 10}])

        :param prices: Tier prices to save.
        :return: A list of errors (if any)
        """
        errors: list[PriceUpdateResultDict] = await self.post_json_api("/V1/products/tier-prices",
                                                                       json={"prices": prices}, **kwargs)
        return errors

    async def replace_tier_prices(self, prices: Sequence[TierPrice], **kwargs: Any) -> list[PriceUpdateResultDict]:
        """Replace all tier prices of the products in ``prices``. Their existing tier prices that are not in
        ``prices`` are deleted. Products that are not in ``prices`` are left untouched.

        Example:

            >>> await self.replace_tier_prices([{"price": 2.99, "price_type": "fixed", "website_id": 0, "sku": "W1033", \
                                                 "customer_group": "ALL GROUPS", "quantity": 10}])

        :param prices: Tier prices to set.
        :return: A list of errors (if any)
        """
        errors: list[PriceUpdateResultDict] = await self.put_json_api("/V1/products/tier-prices",
                                                                      json={"prices": prices}, **kwargs)
        return errors

    async def delete_tier_prices(self, prices: Sequence[TierPrice], **kwargs: Any) -> list[PriceUpdateResultDict]:
        """Delete tier prices.

        Example:

            >>> await self.delete_tier_prices([{"price": 2.99, "price_type": "fixed", "website_id": 0, "sku": "W1033", \
                                                "customer_group": "ALL GROUPS", "quantity": 10}])

        :param prices: Tier prices to delete.
        :return: A list of errors (if any)
        """
        errors: list[PriceUpdateResultDict] = await self.post_json_api("/V1/products/tier-prices-delete",
                                                                       json={"prices": prices}, **kwargs)
        return errors

    # Products
    # ========

    def get_products(self, limit: int = -1, query: Query = None, retry: int = 0, **kwargs: Any) \
            -> AsyncIterator[Product]:
        """Return an async generator of all products.

        :param limit: -1 for unlimited.
        :param query:
        :param retry:
        :return:
        """
        # noinspection PyInvalidCast
        return cast(AsyncIterator[Product],
                    self.get_paginated("/V1/products/", query=query, limit=limit, retry=retry, **kwargs))

    async def get_products_types(self, **kwargs: Any) -> Sequence[MagentoEntity]:
        """Get available product types."""
        ret: Sequence[MagentoEntity] = await self.get_json_api("/V1/products/types", **kwargs)
        return ret

    async def get_product(self, sku: Sku, *,
                          none_on_404: bool = True,
                          **kwargs: Any) -> Product | None:
        """Get a single product by SKU. Return ``None`` if it doesn’t exist.

        :param sku: SKU of the product.
        :param none_on_404:
        :param kwargs:
        :return:
        """
        product: Product | None = await self.get_json_api(f"/V1/products/{escape_path(sku)}",
                                                          none_on_404=none_on_404,
                                                          **kwargs)
        return product

    async def get_product_by_id(self, product_id: int, **kwargs: Any) -> Product | None:
        """Get a product given its id. Return ``None`` if the product doesn’t exist.

        :param product_id: ID of the product
        :return:
        """
        query = make_field_value_query("entity_id", product_id)
        async for product in self.get_products(query=query, limit=1, **kwargs):
            return product
        return None

    async def get_product_by_query(self, query: Query, *, expect_one: bool = True, **kwargs: Any) -> Product | None:
        """Get a product with a custom query. Return ``None`` if the query doesn’t return match any product, and raise
        an exception if it returns more than one, unless ``expect_one`` is set to ``False``.

        :param query:
        :param expect_one: If True (the default), raise an exception if the query returns more than one result.
        :return:
        """
        if not expect_one:
            async for product in self.get_products(query=query, limit=1, **kwargs):
                return product
            return None

        products = [product async for product in self.get_products(query=query, limit=2, **kwargs)]
        if not products:
            return None
        if len(products) == 1:
            return products[0]
        raise MagentoAssertionError(f"Got more than one product for query {query!r}")

    async def get_product_medias(self, sku: Sku, **kwargs: Any) -> list[MediaGalleryEntry]:
        """Get the list of gallery entries associated with the given product.

        :param sku: SKU of the product.
        :return:
        """
        entries: list[MediaGalleryEntry] = await self.get_json_api(f"/V1/products/{escape_path(sku)}/media", **kwargs)
        return entries

    async def get_product_media(self, sku: Sku, media_id: PathId, **kwargs: Any) -> MediaGalleryEntry:
        """Return a gallery entry.

        :param sku: SKU of the product.
        :param media_id:
        :return:
        """
        entry: MediaGalleryEntry = await self.get_json_api(f"/V1/products/{escape_path(sku)}/media/{media_id}",
                                                           **kwargs)
        return entry

    async def save_product_media(self, sku: Sku, media_entry: MediaGalleryEntry | dict[str, Any], **kwargs: Any) -> Any:
        """Save a product media."""
        return await self.post_json_api(f"/V1/products/{escape_path(sku)}/media", json={"entry": media_entry}, **kwargs)

    async def delete_product_media(self, sku: Sku, media_id: PathId, **kwargs: Any) -> Any:
        """Delete a media associated with a product.

        :param sku: SKU of the product
        :param media_id:
        :return:
        """
        return await self.delete_json_api(f"/V1/products/{escape_path(sku)}/media/{media_id}", **kwargs)

    async def save_product(self, product: MagentoEntity, *, save_options: bool | None = None,
                           **kwargs: Any) -> Product:
        """Save a new product. To update a product, use `update_product`.

        :param product: Product to save (can be partial).
        :param save_options: Set the `saveOptions` attribute.
        :return:
        """
        payload = build_product_payload(product, save_options=save_options)

        if "log_response" in kwargs:
            warnings.warn("`log_response` has been deprecated and is now ignored", DeprecationWarning, stacklevel=2)
            del kwargs["log_response"]

        saved_product: Product = await self.post_json_api("/V1/products", json=payload, **kwargs)
        return saved_product

    async def update_product(self, sku: Sku, product: MagentoEntity, *, save_options: bool | None = None,
                             **kwargs: Any) -> Product:
        """Update a product.

        Example:
            >>> await AsyncMagento().update_product("SK1234", {"name": "My New Name"})

        To update the SKU of a product, pass its id along the new SKU and set `save_options=True`:

            >>> await AsyncMagento().update_product("old-sku", {"id": 123, "sku": "new-sku"}, save_options=True)

        :param sku: SKU of the product to update
        :param product: (partial) product data to update
        :param save_options: Set the `saveOptions` attribute.
        :return: Updated product
        """
        payload = build_product_payload(product, save_options=save_options)

        saved_product: Product = await self.put_json_api(f"/V1/products/{escape_path(sku)}", json=payload, **kwargs)
        return saved_product

    async def delete_product(self, sku: Sku, skip_missing: bool = False, throw: bool = True, **kwargs: Any) -> bool:
        """Delete a product given its SKU.

        :param sku:
        :param skip_missing: If true, don’t raise if the product is missing and return False.
        :param throw: Throw on error response
        :param kwargs: Keyword arguments passed to all underlying methods.
        :return: A boolean indicating success.
        """
        try:
            response = await self.delete_api(f"/V1/products/{escape_path(sku)}", throw=throw, **kwargs)
        except (httpx2.HTTPStatusError, MagentoException) as e:
            if skip_missing and e.response is not None and e.response.status_code == 404:
                return False
            raise

        # "Will returned True if deleted"
        # https://magento.redoc.ly/2.3.6-admin/tag/productssku#operation/catalogProductRepositoryV1DeleteByIdDelete
        ok: bool = response.json()
        return ok

    async def async_update_products(self, product_updates: Iterable[MagentoEntity], **kwargs: Any) -> MagentoEntity:
        """Update multiple products using the async bulk API.

        Example:
            >>> await AsyncMagento().async_update_products([{"sku": "SK123", "name": "Abc"},
            ...                                             {"sku": "SK4", "name": "Def"}])

        See https://developer.adobe.com/commerce/webapi/rest/use-rest/bulk-endpoints/

        :param product_updates: Sequence of product data dicts. They MUST contain an `sku` key.
        :return:
        """
        payload = [{"product": product_update} for product_update in product_updates]
        # https://developer.adobe.com/commerce/webapi/rest/use-rest/bulk-endpoints/#responses
        res: MagentoEntity = await self.put_json_api("/V1/products/bySku", json=payload, async_bulk=True, **kwargs)
        return res

    async def get_product_stock_item(self, sku: Sku, *, none_on_404: bool = False, none_on_empty: bool = False,
                                     **kwargs: Any) -> StockItem:
        """Get the stock item for an SKU."""
        stock_item: StockItem = await self.get_json_api(f"/V1/stockItems/{escape_path(sku)}",
                                                        none_on_404=none_on_404,
                                                        none_on_empty=none_on_empty,
                                                        **kwargs)
        return stock_item

    async def update_product_stock_item(self, sku: Sku, stock_item_id: int, stock_item: MagentoEntity,
                                        **kwargs: Any) -> int:
        """Update the stock item of a product.
        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/productsproductSkustockItemsitemId/#operation/PutV1ProductsProductSkuStockItemsItemId

        :param sku: SKU of the product
        :param stock_item_id: Stock item ID. Note that it’s not clear why this ID is needed; it seems to be ignored by
          Magento and products always have a single stock item anyway.
        :param stock_item:
        :return: The stock item ID
        """
        id_: int = await self.put_json_api(f"/V1/products/{escape_path(sku)}/stockItems/{stock_item_id}", json={
            "stockItem": stock_item,
        }, **kwargs)
        return id_

    async def update_product_stock_item_quantity(self, sku: Sku, stock_item_id: int, quantity: int,
                                                 is_in_stock: bool | None = None, **kwargs: Any) -> int:
        """Update the stock item of a product to set its quantity.
        This is a simplified version of ``update_product_stock_item``.

        :param sku: SKU of the product
        :param stock_item_id:
        :param quantity:
        :param is_in_stock: If not set, default to ``quantity > 0``
        :return: The stock item id
        """
        if is_in_stock is None:
            is_in_stock = quantity > 0

        return await self.update_product_stock_item(sku, stock_item_id, {
            "qty": quantity,
            "is_in_stock": is_in_stock,
        }, **kwargs)

    async def get_product_stock_status(self, sku: Sku, none_on_404: bool = False, none_on_empty: bool = False,
                                       **kwargs: Any) -> StockStatus:
        """Get stock status for an SKU."""
        stock_status: StockStatus = await self.get_json_api(f"/V1/stockStatuses/{escape_path(sku)}",
                                                            none_on_404=none_on_404,
                                                            none_on_empty=none_on_empty,
                                                            **kwargs)
        return stock_status

    async def link_child_product(self, parent_sku: Sku, child_sku: Sku, **kwargs: Any) -> bool:
        """Link two products, one as the parent of the other.

        :param parent_sku: SKU of the parent product
        :param child_sku: SKU of the child product
        """
        ok: bool = await self.post_json_api(f"/V1/configurable-products/{escape_path(parent_sku)}/child",
                                            json={"childSku": child_sku}, **kwargs)
        return ok

    async def unlink_child_product(self, parent_sku: Sku, child_sku: Sku, **kwargs: Any) -> bool:
        """Opposite of link_child_product().

        :param parent_sku: SKU of the parent product
        :param child_sku: SKU of the child product
        """
        ok: bool = await self.delete_json_api(
            f"/V1/configurable-products/{escape_path(parent_sku)}/children/{escape_path(child_sku)}",
            **kwargs)
        return ok

    async def save_configurable_product_option(self, sku: Sku, option: MagentoEntity, **kwargs: Any) -> int:
        """Save a configurable product option.

        :param sku: SKU of the product
        :param option: option to save
        :return:
        """
        ret: int = await self.post_json_api(f"/V1/configurable-products/{escape_path(sku)}/options",
                                            json={"option": option}, **kwargs)
        return ret

    async def add_product_website_link(self, sku: Sku, website_id: int, **kwargs: Any) -> bool:
        """Assign a product to a website."""
        # The API also supports PUT but does not explain the difference with POST
        ok: bool = await self.post_json_api(
            f"/V1/products/{escape_path(sku)}/websites",
            json={"productWebsiteLink": {"sku": sku, "website_id": website_id}},
            **kwargs,
        )
        return ok

    async def remove_product_website_link(self, sku: Sku, website_id: int, **kwargs: Any) -> bool:
        """Remove a product from a website."""
        ok: bool = await self.delete_json_api(
            f"/V1/products/{escape_path(sku)}/websites/{escape_path(website_id)}",
            **kwargs,
        )
        return ok

    # Products Attribute Options
    # --------------------------

    async def get_products_attribute_options(self, attribute_code: str, *,
                                             none_on_404: bool = False,
                                             none_on_empty: bool = False,
                                             **kwargs: Any) -> list[AttributeOption]:
        """Get all options for a products attribute."""
        options: list[AttributeOption] = await self.get_json_api(
            f"/V1/products/attributes/{escape_path(attribute_code)}/options",
            none_on_404=none_on_404,
            none_on_empty=none_on_empty,
            **kwargs)
        return options

    async def add_products_attribute_option(self, attribute_code: str, option: dict[str, str], **kwargs: Any) -> str:
        """Add an option to a products attribute.

        https://magento.redoc.ly/2.3.6-admin/#operation/catalogProductAttributeOptionManagementV1AddPost

        :param attribute_code:
        :param option: Dict with label/value keys (mandatory)
        :return: new id
        """
        payload = {"option": option}
        ret: str = await self.post_json_api(f"/V1/products/attributes/{escape_path(attribute_code)}/options",
                                            json=payload, **kwargs)

        ret = ret.removeprefix("id_")

        return ret

    async def delete_products_attribute_option(self, attribute_code: str, option_id: PathId, **kwargs: Any) -> bool:
        """Remove an option to a products attribute.

        :param attribute_code:
        :param option_id:
        :return: Boolean
        """
        ok: bool = await self.delete_json_api(f"/V1/products/attributes/{escape_path(attribute_code)}/options/{option_id}",
                                              **kwargs)
        return ok

    # Aliases
    # -------

    async def get_manufacturers(self, **kwargs: Any) -> list[AttributeOption]:
        """Shortcut for `.get_products_attribute_options("manufacturer")`."""
        return await self.get_products_attribute_options("manufacturer", **kwargs)

    # Sales Rules
    # ===========

    def get_sales_rules(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all sales rules (async generator)."""
        return self.get_paginated("/V1/salesRules/search", query=query, limit=limit, **kwargs)

    # Shipments
    # =========

    async def get_shipment(self, shipment_id: PathId, **kwargs: Any) -> MagentoEntity | None:
        """Get a shipment."""
        shipment: MagentoEntity | None = await self.get_json_api(f"/V1/shipment/{escape_path(shipment_id)}",
                                                                 none_on_404=True,
                                                                 **kwargs)
        return shipment

    async def get_shipment_label(self, shipment_id: PathId, **kwargs: Any) -> str:
        """Get a shipment label.

        If the shipment doesn't exist, or it doesn't have a label, the returned label is an empty string.
        """
        label: str = await self.get_json_api(f"/V1/shipment/{escape_path(shipment_id)}/label", **kwargs)
        return label

    def get_shipment_comments(self, shipment_id: PathId, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get the comments for a shipment."""
        return self.get_paginated(f"/V1/shipment/{escape_path(shipment_id)}/comments", **kwargs)

    def get_shipments(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Return shipments (async generator)."""
        return self.get_paginated("/V1/shipments", query=query, limit=limit, **kwargs)

    async def ship_order(self, order_id: PathId, payload: MagentoEntity, **kwargs: Any) -> str:
        """Ship an order.

        Return the shipment ID as a string.
        Throws a `MagentoException` in case of error.
        """
        response = await self.post_api(f"/V1/order/{order_id}/ship", json=payload, throw=True, **kwargs)
        # The documentation says this key is an int, but in JSON it’s a string
        body: str | dict[str, Any] = response.json()
        return unwrap_ship_order_response(body, response)

    def get_order_shipments(self, order_id: int | str, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get shipments for the given order id."""
        return self.get_shipments(query=make_field_value_query("order_id", order_id), **kwargs)

    async def save_shipment_track(self, track: ShipmentTrack | MagentoEntity, **kwargs: Any) -> ShipmentTrack:
        """Save a shipment track.

        Both ``parent_id`` (the shipment ID) and ``order_id`` are required, and Magento checks the shipment belongs to
        that order. If the track has an existing ``entity_id``, that track is updated.
        Tracks given when creating a shipment still go through ``ship_order``.
        Note the customer is not notified: call ``notify_shipment`` to send the shipment email.

        :param track: Track to save
        :return: Saved track, including its ``entity_id``
        """
        saved_track: ShipmentTrack = await self.post_json_api("/V1/shipment/track", json={"entity": track}, **kwargs)
        return saved_track

    async def delete_shipment_track(self, track_id: PathId, **kwargs: Any) -> bool:
        """Delete a shipment track.

        Note Magento returns ``True`` even if there is no track with this ID.
        """
        ok: bool = await self.delete_json_api(f"/V1/shipment/track/{escape_path(track_id)}", **kwargs)
        return ok

    async def notify_shipment(self, shipment_id: PathId, **kwargs: Any) -> bool:
        """Send the shipment email to the customer."""
        ok: bool = await self.post_json_api(f"/V1/shipment/{escape_path(shipment_id)}/emails", **kwargs)
        return ok

    # Stock
    # =====

    def get_stock_source_links(self, query: Query = None, limit: int = -1, **kwargs: Any) \
            -> AsyncIterator[MagentoEntity]:
        """Get stock source links."""
        return self.get_paginated("/V1/inventory/stock-source-links", query=query, limit=limit, **kwargs)

    async def get_product_salable_quantity(self, sku: Sku, stock_id: int, **kwargs: Any) -> float:
        """Get the salable quantity of a product in a stock.

        This is the quantity Magento will sell after reservations (e.g. pending orders) are deducted, so it differs
        from the quantities of the source items.

        :param sku: SKU of the product
        :param stock_id: ID of the stock
        """
        quantity: float = await self.get_json_api(
            f"/V1/inventory/get-product-salable-quantity/{escape_path(sku)}/{escape_path(stock_id)}",
            none_on_404=False,
            **kwargs,
        )
        return quantity

    async def are_products_salable(self, skus: Sequence[Sku], stock_id: int, **kwargs: Any) -> list[ProductSalability]:
        """Check if products are salable in a stock. Return an empty list if ``skus`` is empty.

        Example:
            >>> await AsyncMagento().are_products_salable(["JP05-A4"], 1)
            [{"sku": "JP05-A4", "stock_id": 1, "salable": True}]

        :param skus: SKUs of the products
        :param stock_id: ID of the stock
        """
        if not skus:
            return []

        salabilities: list[ProductSalability] = await self.get_json_api(
            "/V1/inventory/are-products-salable",
            params={"skus[]": list(skus), "stockId": stock_id},
            none_on_404=False,
            **kwargs,
        )
        return salabilities

    async def get_stock_by_sales_channel(self, sales_channel_type: str, sales_channel_code: str,
                                         **kwargs: Any) -> MagentoEntity:
        """Get the stock linked to a sales channel.

        Example:
            >>> await AsyncMagento().get_stock_by_sales_channel("website", "base")

        :param sales_channel_type: Type of the sales channel, usually ``"website"``
        :param sales_channel_code: Code of the sales channel, e.g. a website code
        """
        stock: MagentoEntity = await self.get_json_api(
            f"/V1/inventory/stock-resolver/{escape_path(sales_channel_type)}/{escape_path(sales_channel_code)}",
            none_on_404=False,
            **kwargs,
        )
        return stock

    # Stores
    # ======

    async def get_store_configs(self, store_codes: list[str] | None = None, **kwargs: Any) -> list[MagentoEntity]:
        """Get store configs."""
        params: dict[str, list[str]] = {}
        if store_codes is not None:
            params = {"storeCodes[]": store_codes}

        configs: list[MagentoEntity] = await self.get_json_api("/V1/store/storeConfigs", params=params, **kwargs)
        return configs

    async def get_store_groups(self, **kwargs: Any) -> list[MagentoEntity]:
        """Get store groups."""
        groups: list[MagentoEntity] = await self.get_json_api("/V1/store/storeGroups", **kwargs)
        return groups

    async def get_store_views(self, **kwargs: Any) -> list[MagentoEntity]:
        """Get store views."""
        views: list[MagentoEntity] = await self.get_json_api("/V1/store/storeViews", **kwargs)
        return views

    async def get_websites(self, **kwargs: Any) -> list[MagentoEntity]:
        """Get websites."""
        websites: list[MagentoEntity] = await self.get_json_api("/V1/store/websites", **kwargs)
        return websites

    async def get_current_store_group_id(self, *, skip_store_groups: bool = False, scope: str | None = None,
                                         **kwargs: Any) -> int:
        """Get the current store group id for the current scope. This is not part of Magento API.

        :param skip_store_groups: If True, assume the current scope is not already a store group.
        :param scope: Override the client's scope
        """
        if scope is None:
            scope = self.scope

        if not skip_store_groups:
            # If the scope is already a store group
            for store_group in await self.get_store_groups(**kwargs):
                if store_group["code"] == scope:
                    id_: int = store_group["id"]
                    return id_

        # If scope is a website
        for website in await self.get_websites(**kwargs):
            if website["code"] == scope:
                id_ = website["default_group_id"]
                return id_

        # If scope is a view
        for view in await self.get_store_views(**kwargs):
            if view["code"] == scope:
                id_ = view["store_group_id"]
                return id_

        raise RuntimeError(f"Can't determine the store group id of scope {scope!r}")

    async def get_root_category_id(self, **kwargs: Any) -> int:
        """Get the root category id of the current scope. This is not part of Magento API."""
        store_group_root_category_id: dict[int, int] = {}

        # We first iterate over store groups because it's faster (fewer API calls)
        # than calling `get_current_store_group_id`.
        store_groups = await self.get_store_groups(**kwargs)
        for store_group in store_groups:
            root_category_id: int = store_group["root_category_id"]

            # If scope is a store group
            if store_group["code"] == self.scope:
                return root_category_id

            store_group_root_category_id[store_group["id"]] = root_category_id

        return store_group_root_category_id[await self.get_current_store_group_id(skip_store_groups=True, **kwargs)]

    # Sources
    # =======

    def get_sources(self, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all sources.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/inventorysources#operation/GetV1InventorySources
        """
        return self.get_paginated("/V1/inventory/sources", query=query, limit=limit, **kwargs)

    async def get_source(self, source_code: str, **kwargs: Any) -> MagentoEntity | None:
        """Get a single source, or `None` if it doesn’t exist.

        https://adobe-commerce.redoc.ly/2.4.6-admin/tag/inventorysourcessourceCode#operation/GetV1InventorySourcesSourceCode
        """
        source: MagentoEntity | None = await self.get_json_api(f"/V1/inventory/sources/{escape_path(source_code)}",
                                                               **kwargs)
        return source

    async def save_source(self, source: MagentoEntity, **kwargs: Any) -> Any:
        """Save a source.

        https://adobe-commerce.redoc.ly/2.4.8-admin/tag/inventorysources#operation/PostV1InventorySources
        """
        # The docs don't specify the return type
        return await self.post_json_api("/V1/inventory/sources", json={"source": source}, **kwargs)

    # Source Items
    # ============

    def get_source_items(self, source_code: str | None = None, sku: str | None = None,
                         *,
                         skus: Iterable[str] | None = None,
                         query: Query = None, limit: int = -1,
                         **kwargs: Any) -> AsyncIterator[SourceItem]:
        """Return an async generator of all source items.

        :param source_code: Optional source_code to filter on. This takes precedence over the query parameter.
        :param sku: Optional SKU to filter on. This takes precedence over the query and the skus parameter.
        :param skus: Optional SKUs list to filter on. This takes precedence of the query parameter.
        :param query: Optional query.
        :param limit: -1 for unlimited.
        :return:
        """
        assert kwargs.get("id_pagination", False) is False, \
            "ID-based pagination is not supported for source items as they don't have an ID"
        kwargs["id_pagination"] = False

        query = build_source_items_query(source_code, sku, skus, query)

        # noinspection PyInvalidCast
        return cast(AsyncIterator[SourceItem],
                    self.get_paginated("/V1/inventory/source-items", query=query, limit=limit, **kwargs))

    async def save_source_items(self, source_items: Sequence[SourceItem | SourceItemIn], **kwargs: Any) -> Any:
        """Save a sequence of source items. Return None if the sequence is empty."""
        if not source_items:
            return None
        # The docs don't specify the return type
        return await self.post_json_api("/V1/inventory/source-items", json={"sourceItems": source_items}, **kwargs)

    async def delete_source_items(self, source_items: Iterable[SourceItem | SourceItemIn], **kwargs: Any) -> Any:
        """Delete a sequence of source items. Only the SKU and the source_code are used.

        Note: Magento returns an error if this is called with empty source_items.

        https://adobe-commerce.redoc.ly/2.4.8-admin/tag/inventorysource items-delete

        :param source_items:
        :param kwargs: Keyword arguments passed to the underlying POST call.
        """
        payload = {
            "sourceItems": [{"sku": s["sku"], "source_code": s["source_code"]} for s in source_items],
        }
        # The docs don't specify the return type
        return await self.post_json_api("/V1/inventory/source-items-delete", json=payload, **kwargs)

    async def delete_source_items_by_source_code(self, source_code: str, **kwargs: Any) -> Any:
        """Delete all source items that have the given ``source_code``.

        :return: The result of `delete_source_items` if there are source items, None otherwise.
        """
        source_items = [item async for item in self.get_source_items(source_code=source_code, **kwargs)]
        if source_items:
            return await self.delete_source_items(source_items, **kwargs)
        return None

    # Taxes
    # =====

    def get_tax_classes(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all tax classes (async generator)."""
        return self.get_paginated("/V1/taxClasses/search", query=query, limit=limit, **kwargs)

    def get_tax_rates(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all tax rates (async generator)."""
        return self.get_paginated("/V1/taxRates/search", query=query, limit=limit, **kwargs)

    def get_tax_rules(self, *, query: Query = None, limit: int = -1, **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get all tax rules (async generator)."""
        return self.get_paginated("/V1/taxRules/search", query=query, limit=limit, **kwargs)

    # Modules
    # =======

    async def get_modules(self, **kwargs: Any) -> list[str]:
        """Get all enabled module names."""
        modules: list[str] = await self.get_json_api("/V1/modules", **kwargs)
        return modules

    # Helpers
    # =======

    # Categories
    # ----------

    async def get_categories_under_root(self, root_category_id: int | None = None, include_root: bool = False,
                                        **kwargs: Any) -> AsyncIterator[Category]:
        """Like get_categories(), but get only categories under a root id.

        :param root_category_id: Optional root category to use.
          If not provided, defaults to the store’s root category id.
        :param include_root: if True, include the root category in the results (default: False).
        :return:
        """
        if root_category_id is None:
            root_category_id = await self.get_root_category_id(**kwargs)

        root_category = await self.get_category(root_category_id, **kwargs)
        if root_category is None:
            return

        path_prefix = root_category["path"]
        if not include_root:
            path_prefix += "/"

        async for category in self.get_categories(path_prefix=path_prefix, **kwargs):
            yield category

    # Products
    # --------

    async def sku_exists(self, sku: str, **kwargs: Any) -> bool:
        """Test if a SKU exists in Magento."""
        # Query a single field to reduce the payload size
        # Update this if you find a more efficient way of doing it
        return await self.get_product(sku, fields="id", **kwargs) is not None

    async def sku_was_bought(self, sku: str, **kwargs: Any) -> bool:
        """Test if there exists at least one order with the given SKU."""
        async for _ in self.get_orders_items(sku=sku, limit=1, fields="sku", **kwargs):
            return True
        return False

    async def skus_were_bought(self, skus: list[str]) -> dict[str, bool]:
        """Equivalent of ``sku_was_bought`` for multiple SKUs. Return a dict of {SKU -> bought?}.

        Note that if some SKUs were bought a lot of times,
        it’s more efficient to call ``sku_was_bought`` on each SKU.

        This makes a unique query to Magento; you might want to batch queries if you have a lot of SKUs.
        """
        q = make_field_value_query("sku", ",".join(skus), "in")

        bought_skus_dict: dict[str, bool] = dict.fromkeys(skus, False)
        async for order_item in self.get_orders_items(query=q, fields="sku"):
            bought_skus_dict[order_item["sku"]] = True

            if all(bought_skus_dict.values()):
                break

        return bought_skus_dict

    # Internals
    # =========

    def make_full_path(self, path: str,
                       async_bulk: bool = False,
                       scope: str | None = None) -> str:
        """Expand an API path."""
        return make_full_path(path, scope=self.scope if scope is None else scope, async_bulk=async_bulk)

    def raise_for_response(self, response: httpx2.Response) -> None:
        """Raise an exception if the response is an error."""
        if response.is_success:
            return

        error = extract_magento_error(response)
        if error is not None:
            raise error

        super().raise_for_response(response)

    async def request_api(self, method: str, path: str, *,
                          async_bulk: bool = False,
                          throw: bool | None = False,
                          retry: int = 0,
                          scope: str | None = None,
                          fields: str | None = None,
                          **kwargs: Any) -> httpx2.Response:
        """Equivalent of .request() that prefixes the path with the base API URL.

        :param method: HTTP method
        :param path: API path. This must start with "/V1/"
        :param async_bulk: if True, use the "/async/bulk" prefix.
            https://devdocs.magento.com/guides/v2.3/rest/bulk-endpoints.html
        :param throw: if True, raise an exception if the response is an error
        :param retry: if non-zero, retry the request that many times if there is an error, sleeping for 10s between
            each request.
        :param scope: Overrides the client's scope for this request
        :param fields: Overrides the `params["fields"]`
        :param kwargs: Keyword arguments passed to ``.request()``
        :return:
        """
        full_path = self.make_full_path(path, async_bulk=async_bulk, scope=scope)
        add_fields_to_params(kwargs, fields)

        self.log_debug(f"{method} {full_path}")
        r = await super().request_api(method, full_path, throw=False, **kwargs)
        while not r.is_success and retry > 0:
            retry -= 1
            await asyncio.sleep(RETRY_SLEEP_SECONDS)
            r = await super().request_api(method, full_path, throw=False, **kwargs)

        if throw:
            self.raise_for_response(r)
        return r

    async def get_paginated(self, path: str, *,
                            query: Query = None,
                            limit: int = -1,
                            retry: int = 0,
                            page_size: int | None = None,
                            fields: dict[str, Any] | str | None = None,
                            id_pagination: bool = False,
                            id_field: str = "entity_id",
                            **kwargs: Any) -> AsyncIterator[MagentoEntity]:
        """Get a paginated API path.

        :param path:
        :param query:
        :param limit: -1 for no limit
        :param retry:
        :param page_size: The default is `self.PAGE_SIZE`
        :param fields: Fields to retrieve for each item. Don't wrap them in `items[]`
        :param id_pagination: Enable the experimental ID-based pagination.
          Magento’s queries can be very slow due to some poorly designed use of offsets. This circumvents the issue by
          sorting by items by ID, and then on each query get the items with the IDs higher than the previous ones.
          Note this is still experimental and subject to change,
          and does not support queries with multiple filter groups for now.
        :param id_field: ID field to use for the experimental ID-based pagination.
        :return:
        """
        if limit == 0:
            return

        base_query, id_filter_index, fields = prepare_pagination(
            query,
            limit=limit,
            page_size=page_size,
            default_page_size=self.PAGE_SIZE,
            fields=fields,
            id_pagination=id_pagination,
            id_field=id_field,
        )

        current_page = 1
        count = 0
        last_id = 0

        while True:
            page_query = build_page_query(
                base_query,
                id_pagination=id_pagination,
                id_field=id_field,
                id_filter_index=id_filter_index,
                last_id=last_id,
                current_page=current_page,
            )

            res = await self.get_json_api(path, page_query,
                                          none_on_404=False,
                                          none_on_empty=False,
                                          retry=retry,
                                          fields=fields,
                                          **kwargs)

            items, total_count = extract_paginated_items(res)
            if not items:
                break

            for item in items:
                if count and count % 1000 == 0:
                    self.log_debug(f"loaded {count} items")
                yield item
                count += 1
                if count >= total_count:
                    return

                if count >= limit > 0:
                    return

                if id_pagination:
                    last_id = extract_item_id(item, id_field)

            if not id_pagination:
                current_page += 1

    def log_debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log a message. Subclasses can implement this for debug logs."""
        pass
