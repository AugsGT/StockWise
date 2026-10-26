"""Staff, reference data, suppliers and products. All names are invented."""

import math
from dataclasses import dataclass
from decimal import Decimal

from apps.accounts import roles
from apps.accounts.models import User
from apps.catalog import services as catalog
from apps.core.models import Setting
from apps.suppliers import services as suppliers

# name, shelf life in days (None: no expiry), price range, peak day of year, season swing,
# weekend factor, items. The first items of each category exist even in a small catalogue.
CATEGORIES = [
    ("Dairy", 14, (0.8, 6), 15, 0.05, 1.05,
     ["Whole milk 1 l", "Salted butter 250 g", "Natural yoghurt 500 g", "Cheddar 200 g",
      "Cream 300 ml", "Paneer 200 g", "Curd 400 g", "Mozzarella 125 g"]),
    ("Bakery", 5, (0.9, 5), 355, 0.10, 1.20,
     ["Sliced bread", "Bread rolls 6", "Croissants 4", "Fruit bun 4",
      "Bagels 4", "Wholemeal loaf", "Flatbread 5", "Muffins 4"]),
    ("Produce", 8, (1.0, 7), 190, 0.25, 1.15,
     ["Bananas", "Tomatoes", "Apples", "Onions", "Potatoes", "Carrots", "Mangoes", "Cucumbers"]),
    ("Beverages", None, (0.6, 8), 180, 0.35, 1.30,
     ["Cola 1.5 l", "Orange juice 1 l", "Sparkling water 1 l", "Ground coffee 250 g",
      "Black tea 80 bags", "Lemonade 1.5 l", "Iced tea 1 l", "Energy drink 250 ml"]),
    ("Pantry", None, (0.7, 9), 20, 0.08, 1.00,
     ["Spaghetti 500 g", "Tomato pasta sauce", "Basmati rice 2 kg", "Wheat flour 1 kg",
      "White sugar 1 kg", "Sunflower oil 1 l", "Table salt 1 kg", "Red lentils 1 kg"]),
    ("Snacks", None, (0.6, 5), 355, 0.20, 1.40,
     ["Salted crisps 150 g", "Salsa dip", "Chocolate bar", "Butter biscuits",
      "Mixed nuts 200 g", "Popcorn 100 g", "Wafer rolls", "Crackers 200 g"]),
    ("Frozen", 180, (1.5, 9), 200, 0.20, 1.10,
     ["Vanilla ice cream 1 l", "Garden peas 1 kg", "Oven chips 1 kg", "Margherita pizza",
      "Fish fingers 10", "Sweet corn 750 g", "Berry mix 500 g", "Vegetable spring rolls"]),
    ("Household", None, (1.0, 12), 100, 0.03, 1.10,
     ["Dish soap 750 ml", "Laundry powder 2 kg", "Kitchen roll 2", "Bin bags 30",
      "Surface spray", "Sponges 5", "Foil 20 m", "Matches 10"]),
    ("Personal care", None, (1.2, 10), 100, 0.03, 1.05,
     ["Toothpaste 100 ml", "Shampoo 400 ml", "Hand soap", "Body lotion 250 ml",
      "Toothbrush", "Tissues 100", "Shower gel 500 ml", "Cotton buds 200"]),
    ("Chilled meals", 10, (2.0, 9), 15, 0.10, 1.25,
     ["Hummus 200 g", "Fresh soup 600 g", "Ready lasagne", "Coleslaw 300 g",
      "Fresh pasta 250 g", "Pesto 150 g", "Falafel 200 g", "Salad bowl"]),
]
KG_CATEGORY = "Produce"
BRANDS = ["Larkfield", "Bluebarn", "Quayside", "Redfern", "Meadowby", "Northgate", "Sunhollow", "Elmstead"]
SUPPLIER_NAMES = ["Orchard", "Harbour", "Summit", "Riverbend", "Copperfield", "Highmoor", "Willowby", "Granite"]
SUPPLIER_KINDS = ["Wholesale", "Distribution", "Foods", "Trading"]
# Items often bought together.
AFFINITIES = [
    ("Sliced bread", "Salted butter 250 g"),
    ("Spaghetti 500 g", "Tomato pasta sauce"),
    ("Salted crisps 150 g", "Salsa dip"),
]


@dataclass
class Item:
    """A generated product and the demand facts the simulation needs."""

    product: object
    category: str
    item_name: str
    supplier: int  # position in the supplier list
    shelf: int | None
    cost: Decimal
    rate: float  # expected units a day before weekday, season and scenarios
    popularity: float
    peak: int
    swing: float
    weekend: float

    @property
    def is_kg(self):
        return self.category == KG_CATEGORY


@dataclass
class SupplierProfile:
    supplier: object
    lead_days: int
    late_chance: float
    partial_chance: float
    cancel_chance: float


@dataclass
class Store:
    admin: object
    manager: object
    stock: object
    cashiers: list
    categories: dict
    suppliers: list
    items: list


def _user(username, role):
    # No password is set: nobody can sign in as a generated user.
    return User.objects.create_user(username=username, password=None, role=role)


def create_staff():
    admin = _user("demo_admin", roles.ADMIN)
    Setting.objects.update_or_create(key="data_source", defaults={"value": "SYNTHETIC", "updated_by": admin})
    return (
        admin, _user("demo_manager", roles.MANAGER), _user("demo_stock", roles.STOCK),
        [_user(f"demo_cashier{n}", roles.CASHIER) for n in (1, 2, 3)],
    )


def _supplier_name(number):
    first = SUPPLIER_NAMES[number % len(SUPPLIER_NAMES)]
    kind = SUPPLIER_KINDS[(number // len(SUPPLIER_NAMES) + number) % len(SUPPLIER_KINDS)]
    return f"{first} {kind}"


def create_suppliers(manager, count, rng):
    profiles = []
    for number in range(count):
        lead = int(rng.integers(2, 7))
        supplier = suppliers.save_supplier(
            manager, {"name": _supplier_name(number), "default_lead_time_days": lead}
        )
        profiles.append(SupplierProfile(
            supplier=supplier, lead_days=lead,
            late_chance=float(rng.uniform(0.03, 0.2)),
            partial_chance=float(rng.uniform(0.02, 0.1)),
            cancel_chance=float(rng.uniform(0.0, 0.03)),
        ))
    return profiles


def _plan(count, rng):
    """(category position, item name, brand) for each product, spread over the categories."""
    plans = []
    used = set()
    position = 0
    while len(plans) < count:
        category = position % len(CATEGORIES)
        names = CATEGORIES[category][6]
        turn = position // len(CATEGORIES)
        item = names[turn % len(names)]
        brand = BRANDS[int(rng.integers(len(BRANDS)))]
        while (item, brand) in used:
            free = [b for b in BRANDS if (item, b) not in used]
            if not free:
                break
            brand = free[0]
        if (item, brand) not in used:
            used.add((item, brand))
            plans.append((category, item, brand))
        position += 1
    return plans


def create_products(manager, config, profiles, rng):
    """Returns ({category name: category}, items)."""
    categories = {row[0]: catalog.create_reference(manager, "category", {"name": row[0]}) for row in CATEGORIES}
    brands = {name: catalog.create_reference(manager, "brand", {"name": name}) for name in BRANDS}
    each = catalog.create_reference(manager, "unit", {"name": "each", "decimal_places": 0})
    kg = catalog.create_reference(manager, "unit", {"name": "kg", "decimal_places": 3})
    tax = catalog.create_reference(manager, "tax_rate", {"name": "Demo 5%", "percent": "5"})

    plans = _plan(config.products, rng)
    popularity = rng.lognormal(0, 0.8, len(plans))
    # Average units a day across the shop, shared out by popularity.
    units_a_day = config.sales_per_day * 3.0
    rates = units_a_day * popularity / popularity.sum()

    items = []
    for number, (position, item_name, brand) in enumerate(plans):
        name, shelf, (low, high), peak, swing, weekend, _ = CATEGORIES[position]
        price = Decimal(f"{rng.uniform(low, high):.2f}")
        cost = (price * Decimal(f"{rng.uniform(0.55, 0.78):.3f}")).quantize(Decimal("0.0001"))
        rate = float(rates[number])
        home = position % config.suppliers
        # With more suppliers than categories, share each category between several.
        if config.suppliers > len(CATEGORIES):
            home = (position + len(CATEGORIES) * (number // len(CATEGORIES) % 2)) % config.suppliers
        lead = profiles[home].lead_days
        product = catalog.create_product(manager, {
            "sku": f"SYN-{number + 1:04d}",
            "name": f"{brand} {item_name}",
            "category_id": categories[name].id,
            "brand_id": brands[brand].id,
            "unit_id": (kg if name == KG_CATEGORY else each).id,
            "tax_rate_id": tax.id,
            "sell_price": str(price),
            "default_cost": str(cost),
            "safety_stock": str(math.ceil(rate * 2)),
            "reorder_point": str(math.ceil(rate * (lead + 2))),
            "tracks_expiry": shelf is not None,
            "restock_returns": shelf is None,
        }, barcodes=[f"290{number + 1:010d}"])
        product = catalog.set_status(manager, product.id, "ACTIVE")
        suppliers.link_product(
            manager, profiles[home].supplier.id, product.id, unit_cost=str(cost), is_preferred=True,
            min_order_qty="0", order_multiple="1" if name == KG_CATEGORY or rate < 3 else "6",
        )
        if number % 4 == 0:
            other = profiles[(home + 1) % config.suppliers]
            suppliers.link_product(
                manager, other.supplier.id, product.id,
                unit_cost=str((cost * Decimal("1.08")).quantize(Decimal("0.0001"))),
            )
        items.append(Item(
            product=product, category=name, item_name=item_name, supplier=home, shelf=shelf, cost=cost,
            rate=rate, popularity=float(popularity[number]), peak=peak, swing=swing, weekend=weekend,
        ))
    return categories, items
