"""Agent tools for the Northwind wholesale trading environment."""

from typing import TypedDict

from .runtime import Environment, ToolError, tool

POLICY = """# Northwind order desk

You help wholesale customers of Northwind Traders, a food importer, find products, place orders and follow them up.

## Data

- Products belong to a category and a supplier, have a list price per unit, a stock level and may be discontinued.
- Customers are companies with a contact person and an address.
- An order belongs to one customer, is handled by one employee and ships with one of three shippers.
  It has an order date, a required date, a shipped date once it leaves, a freight charge and a ship-to address.
- Each order line names one product with its unit price, quantity and discount.
  A line's amount is unit price times quantity times one minus the discount.

## Rules for the desk

- Identify the customer by customer ID or company name before placing or changing an order.
- Order only products that are not discontinued and have enough units in stock; placing an order takes the units out of stock.
- One order lists each product at most once.
- Prices come from the catalog. The desk does not set discounts or choose the shipper; Northwind decides both when the order is placed, and you report them from the order.
- An order ships to the customer's address unless the customer gives another one.
- Only orders that have not shipped can be cancelled or have their ship-to address changed.
  Cancelling an order returns its units to stock.
"""


class OrderItem(TypedDict):
    product_id: int
    quantity: int


ORDER_LINES = """
    SELECT d.ProductID, p.ProductName, d.UnitPrice, d.Quantity, d.Discount,
           round(d.UnitPrice * d.Quantity * (1 - d.Discount), 2) AS Amount
    FROM "Order Details" d JOIN Products p ON p.ProductID = d.ProductID
    WHERE d.OrderID = ? ORDER BY d.ProductID
"""


def like(text):
    return "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class NorthwindEnvironment(Environment):
    name = "northwind"
    today = "2023-11-01 09:00:00"
    #: Days between an order and the date the customer needs it, as in most seed orders.
    required_days = 14

    @tool
    def search_products(
        self,
        name: str | None = None,
        category: str | None = None,
        include_discontinued: bool = False,
    ):
        """Search products by part of the name or by category name.

        Args:
            name: Part of the product name, ignoring case.
            category: Exact category name, such as Beverages or Seafood.
            include_discontinued: Also list discontinued products.
        """
        sql = """SELECT p.ProductID, p.ProductName, c.CategoryName, p.QuantityPerUnit,
                        p.UnitPrice, p.UnitsInStock, p.Discontinued
                 FROM Products p LEFT JOIN Categories c ON c.CategoryID = p.CategoryID
                 WHERE (:name IS NULL OR p.ProductName LIKE :pattern ESCAPE '\\')
                   AND (:category IS NULL OR c.CategoryName = :category)
                   AND (:all OR p.Discontinued = '0')
                 ORDER BY p.ProductID"""
        return self.rows(
            sql,
            {
                "name": name,
                "pattern": like(name) if name else None,
                "category": category,
                "all": include_discontinued,
            },
        )

    @tool
    def get_product(self, product_id: int):
        """Return one product with its category, supplier, price and stock.

        Args:
            product_id: The product's ID.
        """
        return self.require(
            """SELECT p.*, c.CategoryName, s.CompanyName AS SupplierName, s.Country AS SupplierCountry
               FROM Products p LEFT JOIN Categories c ON c.CategoryID = p.CategoryID
               LEFT JOIN Suppliers s ON s.SupplierID = p.SupplierID WHERE p.ProductID = ?""",
            (product_id,),
            "Product",
        )

    @tool
    def list_categories(self):
        """List product categories with their descriptions."""
        return self.rows("SELECT CategoryID, CategoryName, Description FROM Categories")

    @tool
    def find_customers(self, company: str | None = None, contact: str | None = None):
        """Find customers by part of the company name or of the contact's name.

        Args:
            company: Part of the company name, ignoring case.
            contact: Part of the contact person's name, ignoring case.
        """
        if not company and not contact:
            raise ToolError("invalid_argument", "Give a company or a contact name")
        return self.rows(
            """SELECT CustomerID, CompanyName, ContactName, City, Country FROM Customers
               WHERE (:company IS NULL OR CompanyName LIKE :c ESCAPE '\\')
                 AND (:contact IS NULL OR ContactName LIKE :p ESCAPE '\\')
               ORDER BY CustomerID""",
            {
                "company": company,
                "c": like(company) if company else None,
                "contact": contact,
                "p": like(contact) if contact else None,
            },
            limit=20,
        )

    @tool
    def get_customer(self, customer_id: str):
        """Return one customer's company, contact and address details.

        Args:
            customer_id: The customer's five-letter ID, such as ALFKI.
        """
        return self.require(
            "SELECT * FROM Customers WHERE CustomerID = ?", (customer_id,), "Customer"
        )

    @tool
    def list_orders(self, customer_id: str, unshipped_only: bool = False):
        """List a customer's orders, newest first, at most 50, with each order's line count.

        Args:
            customer_id: The customer's ID.
            unshipped_only: Only orders that have not shipped yet.
        """
        self.require("SELECT 1 FROM Customers WHERE CustomerID = ?", (customer_id,), "Customer")
        return self.rows(
            """SELECT o.OrderID, o.OrderDate, o.RequiredDate, o.ShippedDate, o.ShipVia,
                      o.Freight, o.ShipCountry,
                      (SELECT count(*) FROM "Order Details" d WHERE d.OrderID = o.OrderID) AS Lines
               FROM Orders o WHERE o.CustomerID = ? AND (NOT ? OR o.ShippedDate IS NULL)
               ORDER BY o.OrderDate DESC, o.OrderID DESC""",
            (customer_id, unshipped_only),
        )

    @tool
    def get_order(self, order_id: int):
        """Return one order with its shipper, ship-to address, lines and totals.

        Args:
            order_id: The order's ID.
        """
        order = self.require(
            """SELECT o.*, s.CompanyName AS ShipperName,
                      e.FirstName || ' ' || e.LastName AS EmployeeName
               FROM Orders o LEFT JOIN Shippers s ON s.ShipperID = o.ShipVia
               LEFT JOIN Employees e ON e.EmployeeID = o.EmployeeID WHERE o.OrderID = ?""",
            (order_id,),
            "Order",
        )
        lines = self.rows(ORDER_LINES, (order_id,), limit=100)
        order["lines"] = lines
        order["Subtotal"] = round(sum(line["Amount"] for line in lines), 2)
        order["Total"] = round(order["Subtotal"] + float(order["Freight"] or 0), 2)
        return order

    @tool
    def list_shippers(self):
        """List the shipping companies with their phone numbers."""
        return self.rows("SELECT * FROM Shippers ORDER BY ShipperID")

    @tool(write=True)
    def place_order(
        self,
        customer_id: str,
        items: list[OrderItem],
        ship_country: str | None = None,
        ship_city: str | None = None,
        ship_address: str | None = None,
        ship_postal_code: str | None = None,
    ):
        """Place an order at catalog prices and return it with the shipper and discounts.

        Args:
            customer_id: The customer's ID.
            items: Products and quantities, each product at most once, at most 30 items.
            ship_country: Ship to this country instead of the customer's address.
            ship_city: City of the other ship-to address.
            ship_address: Street of the other ship-to address.
            ship_postal_code: Postal code of the other ship-to address.
        """
        customer = self.require(
            "SELECT * FROM Customers WHERE CustomerID = ?", (customer_id,), "Customer"
        )
        if not 1 <= len(items) <= 30:
            raise ToolError("invalid_argument", "An order has 1 to 30 items")
        products = [item["product_id"] for item in items]
        if len(set(products)) != len(products):
            raise ToolError("invalid_argument", "List each product at most once")
        catalog = {}
        for item in items:
            if item["quantity"] < 1:
                raise ToolError("invalid_argument", "Quantities must be at least 1")
            product = self.require(
                "SELECT * FROM Products WHERE ProductID = ?",
                (item["product_id"],),
                f"Product {item['product_id']}",
            )
            if product["Discontinued"] != "0":
                raise ToolError("discontinued", f"{product['ProductName']} is discontinued")
            if (product["UnitsInStock"] or 0) < item["quantity"]:
                raise ToolError(
                    "insufficient_stock",
                    f"{product['ProductName']} has {product['UnitsInStock']} units in stock",
                )
            catalog[item["product_id"]] = product
        other = (ship_country, ship_city, ship_address, ship_postal_code)
        if any(other) and not all((ship_country, ship_city, ship_address)):
            raise ToolError(
                "invalid_argument", "Another ship-to address needs a country, city and street"
            )
        ship = (
            {
                "ShipName": customer["CompanyName"],
                "ShipAddress": ship_address,
                "ShipCity": ship_city,
                "ShipRegion": None,
                "ShipPostalCode": ship_postal_code,
                "ShipCountry": ship_country,
            }
            if any(other)
            else {
                "ShipName": customer["CompanyName"],
                "ShipAddress": customer["Address"],
                "ShipCity": customer["City"],
                "ShipRegion": customer["Region"],
                "ShipPostalCode": customer["PostalCode"],
                "ShipCountry": customer["Country"],
            }
        )
        order_id = self.db.execute("SELECT coalesce(max(OrderID), 0) + 1 FROM Orders")
        order_id = order_id.fetchone()[0]
        order = self.decide(
            "Orders", {"OrderID": order_id, "CustomerID": customer_id, **ship}, ("ShipVia",)
        )
        rng = self.rng("freight", order_id)
        freight = self.db.execute(
            "SELECT Freight FROM Orders WHERE ShipVia = ? ORDER BY OrderID LIMIT 1 OFFSET ?",
            (order["ShipVia"], rng.randrange(1000)),
        ).fetchone()
        employee = self.db.execute(
            "SELECT EmployeeID FROM Employees ORDER BY EmployeeID LIMIT 1 OFFSET ?",
            (rng.randrange(self.db.execute("SELECT count(*) FROM Employees").fetchone()[0]),),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO Orders (OrderID, CustomerID, EmployeeID, OrderDate, RequiredDate,
                   ShippedDate, ShipVia, Freight, ShipName, ShipAddress, ShipCity, ShipRegion,
                   ShipPostalCode, ShipCountry)
               VALUES (:OrderID, :CustomerID, :EmployeeID, :OrderDate,
                   datetime(:OrderDate, :required), NULL, :ShipVia, :Freight, :ShipName,
                   :ShipAddress, :ShipCity, :ShipRegion, :ShipPostalCode, :ShipCountry)""",
            order
            | {
                "EmployeeID": employee,
                "OrderDate": self.today,
                "required": f"+{self.required_days} days",
                "Freight": freight[0] if freight else 0,
            },
        )
        for item in items:
            line = self.decide(
                "Order Details",
                {
                    "OrderID": order_id,
                    "ProductID": item["product_id"],
                    "UnitPrice": catalog[item["product_id"]]["UnitPrice"],
                    "Quantity": item["quantity"],
                },
                ("Discount",),
            )
            self.db.execute(
                """INSERT INTO "Order Details" (OrderID, ProductID, UnitPrice, Quantity, Discount)
                   VALUES (:OrderID, :ProductID, :UnitPrice, :Quantity, :Discount)""",
                line,
            )
            self.db.execute(
                "UPDATE Products SET UnitsInStock = UnitsInStock - ? WHERE ProductID = ?",
                (item["quantity"], item["product_id"]),
            )
        return self.get_order(order_id)

    def unshipped(self, order_id):
        order = self.require("SELECT * FROM Orders WHERE OrderID = ?", (order_id,), "Order")
        if order["ShippedDate"] is not None:
            raise ToolError(
                "already_shipped", f"Order {order_id} shipped on {order['ShippedDate']}"
            )
        return order

    @tool(write=True)
    def cancel_order(self, order_id: int):
        """Cancel an order that has not shipped and return its units to stock.

        Args:
            order_id: The order's ID.
        """
        self.unshipped(order_id)
        lines = self.rows(ORDER_LINES, (order_id,), limit=100)
        for line in lines:
            self.db.execute(
                "UPDATE Products SET UnitsInStock = UnitsInStock + ? WHERE ProductID = ?",
                (line["Quantity"], line["ProductID"]),
            )
        self.db.execute('DELETE FROM "Order Details" WHERE OrderID = ?', (order_id,))
        self.db.execute("DELETE FROM Orders WHERE OrderID = ?", (order_id,))
        return {"cancelled": order_id, "lines_returned_to_stock": len(lines)}

    @tool(write=True)
    def change_ship_address(
        self,
        order_id: int,
        ship_address: str,
        ship_city: str,
        ship_country: str,
        ship_postal_code: str | None = None,
    ):
        """Change where an order that has not shipped will go. The shipper does not change.

        Args:
            order_id: The order's ID.
            ship_address: New street address.
            ship_city: New city.
            ship_country: New country.
            ship_postal_code: New postal code.
        """
        self.unshipped(order_id)
        self.db.execute(
            """UPDATE Orders SET ShipAddress = ?, ShipCity = ?, ShipCountry = ?,
                   ShipPostalCode = ?, ShipRegion = NULL WHERE OrderID = ?""",
            (ship_address, ship_city, ship_country, ship_postal_code, order_id),
        )
        return self.get_order(order_id)
