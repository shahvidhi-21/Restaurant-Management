# Restaurant Management System (Inventory & Orders)

A Django-based restaurant inventory, recipe, and order management web application with role-based access (Admin and Staff), live menu item availability calculation, transactional stock deduction and restoration, stock movement audit logs, printable order receipts, and sales reports with CSV exports.

---

## Features

- **Authentication & Role-Based Access**
  - Session-based login/logout with brute-force protection (5 failed attempts trigger a 5-minute lock per IP and username).
  - **Admin (`is_superuser=True`):** Full dashboard with revenue and 7-day sales preview, ingredient & stock replenishment management, menu & recipe configuration, staff user management (create, edit, activate/deactivate, reset password), stock movement history, sales analytics, and CSV exports.
  - **Staff (`is_superuser=False`):** Staff dashboard with personal order stats and low-stock alerts, read-only ingredient & active menu views, full lifecycle management for their own orders, printable receipts, and self-service password changes.
- **Ingredient & Stock Management**
  - Track ingredients in `g` (Gram), `ml` (Milliliter), or `pcs` (Pieces) with configurable `low_stock_threshold`.
  - Admin replenishment workflow and automatic `StockMovement` audit logging for opening stock, replenishments, order confirmations, order cancellations, and manual adjustments.
  - Protection against deleting ingredients used in recipes or order consumptions, and unit-locking once an ingredient is attached to a recipe.
- **Menu & Recipe Management**
  - Categorized menu items (`Starters`, `Main Course`, `Snacks & Sandwiches`, `Beverages`, `Desserts`, `Other`) with activate/deactivate toggles.
  - Per-serving ingredient recipes (`Recipe`) and live **servings available** calculation showing the limiting ingredients.
- **Transactional Order Lifecycle**
  - Supports `Dine-in` (with table number `1`–`500`) and `Takeaway` orders.
  - Server-side price snapshots (`unit_price`) and automatic `total_amount` calculation.
  - **Pending:** Orders can be edited freely; no stock is deducted yet.
  - **Confirm (`Pending -> Confirmed`):** Atomically verifies active items, recipes, and stock inside `transaction.atomic()`, deducts all required ingredients, creates `OrderConsumption` records, and logs `StockMovement` entries. Any shortage rolls back the entire transaction with detailed shortage messages.
  - **Complete (`Confirmed -> Completed`):** Marks the order complete for sales and revenue reporting.
  - **Cancel (`Pending/Confirmed -> Cancelled`):** Cancelling a confirmed order atomically restores consumed ingredient quantities to stock once and logs `StockMovement` entries.
- **Printable Receipts & Reporting**
  - Printable receipts for confirmed and completed orders.
  - Admin Sales Report with preset periods (`Today`, `Last 7 days`, `Last 30 days`, `This month`, `Custom range`, etc.), day/month/year grouping, Chart.js bar/doughnut visualizations, top-selling items, and spreadsheet-safe CSV exports for sales, top items, and filtered orders.

---

## Tech Stack

- **Backend:** Python 3.11+, Django 5.2.20
- **Database:** SQLite (`db.sqlite3` for local development)
- **Frontend:** Server-rendered Django Templates, Bootstrap 5.3.3, Bootstrap Icons 1.11.3, Inter Google Font, Chart.js 4.4.3 (via CDN), and custom CSS (`resturant/static/resturant/css/theme.css`)

---

### Sample Local Demo Users

After running `python manage.py migrate`, you can create sample Admin and Staff accounts for local testing (change passwords before any shared deployment):

| Role | Username | Example Local Password | Permissions |
| :--- | :--- | :--- | :--- |
| **Admin** | `admin` | `admin` | Full access (users, ingredients, menu, recipes, all orders, stock history, reports) |
| **Staff** | `staff` | `StaffPass#2026` | Create/manage own orders, view ingredients & active menu |


---

## Installation & Local Setup

1. **Clone the repository**
   ```bash
   git clone https://github.com/shahvidhi-21/Restaurant-Management.git
   cd Restaurant-Management
   ```

2. **Create and activate a virtual environment**
   - **Windows (PowerShell):**
     ```powershell
     python -m venv .venv
     .\.venv\Scripts\Activate.ps1
     ```
   - **macOS / Linux:**
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```

3. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

4. **Apply database migrations**
   ```bash
   python manage.py migrate
   ```

5. **Create an Admin user**
   ```bash
   python manage.py createsuperuser
   ```

6. **Run the development server**
   ```bash
   python manage.py runserver
   ```
   Open `http://127.0.0.1:8000/` in your browser and sign in.

---

## Docker Setup

You can run the application in Docker without installing Python or Django locally.

### Option A: Using Docker Compose (Recommended)

1. **Build and start the container** (runs migrations automatically on startup):
   ```bash
   docker-compose up --build
   ```
   Open `http://127.0.0.1:8000/` in your browser.

2. **Create a superuser or run commands inside the running container** (in a second terminal):
   ```bash
   docker-compose exec web python manage.py createsuperuser
   ```

3. **Run automated tests inside the container:**
   ```bash
   docker-compose exec web python manage.py test
   ```

4. **Stop the container:**
   ```bash
   docker-compose down
   ```

### Option B: Using Plain Docker

```bash
docker build -t restaurant-management .
docker run --rm -p 8000:8000 restaurant-management
```

---

## Sample Data Setup

Because `db.sqlite3` is excluded via `.gitignore`, a fresh clone starts with an empty database. Run the command below (locally or prefixed with `docker-compose exec web`) to populate sample users, ingredients, menu items, and recipes:

```bash
python manage.py shell -c "
from decimal import Decimal
from django.contrib.auth.models import User
from resturant.models import Ingrident, MenuItem, Recipe

if not User.objects.filter(username='admin').exists():
    User.objects.create_superuser('admin', 'admin@example.com', 'admin')
if not User.objects.filter(username='staff').exists():
    User.objects.create_user('staff', password='StaffPass#2026', first_name='Demo', last_name='Staff')

rice, _ = Ingrident.objects.get_or_create(name='Rice', defaults={'unit': 'g', 'quantity': 2000, 'low_stock_threshold': 10})
paneer, _ = Ingrident.objects.get_or_create(name='Paneer', defaults={'unit': 'g', 'quantity': 1000, 'low_stock_threshold': 10})
oil, _ = Ingrident.objects.get_or_create(name='Oil', defaults={'unit': 'ml', 'quantity': 500, 'low_stock_threshold': 10})
bread, _ = Ingrident.objects.get_or_create(name='Bread', defaults={'unit': 'pcs', 'quantity': 20, 'low_stock_threshold': 10})

pr, _ = MenuItem.objects.get_or_create(name='Paneer Rice', defaults={'category': 'main', 'price': Decimal('180.00'), 'is_active': True})
ps, _ = MenuItem.objects.get_or_create(name='Paneer Sandwich', defaults={'category': 'snack', 'price': Decimal('120.00'), 'is_active': True})

for ing, qty in [(rice, 200), (paneer, 100), (oil, 20)]:
    Recipe.objects.get_or_create(menu_item=pr, ingredient=ing, defaults={'quantity_required': qty})
for ing, qty in [(bread, 2), (paneer, 80), (oil, 10)]:
    Recipe.objects.get_or_create(menu_item=ps, ingredient=ing, defaults={'quantity_required': qty})

print('Sample data ready.')
"
```

---

## Running Automated Tests

```bash
python manage.py test
```

The test suite in `resturant/tests.py` covers authentication, user management, ingredient/menu/recipe validations, live dish availability, order creation, stock deduction on confirmation, insufficient stock rollback, cancellation stock restoration, stock movement logging, dashboard metrics, and sales reports.

---

## Assumptions & Incomplete Features

- **Server-Rendered Web App:** Views return HTML pages or CSV downloads using Django session cookies and CSRF protection; REST/JSON API endpoints are not implemented.
- **External CDN Dependencies:** Bootstrap 5.3.3, Bootstrap Icons, Google Fonts (`Inter`), and Chart.js 4.4.3 are loaded from CDNs, so an internet connection is needed for full styling and charts.
- **Integer Stock Units:** Ingredient and recipe quantities are whole integers (`PositiveIntegerField`) in `g`, `ml`, or `pcs`.
- **Order Constraints:** Supports `Dine-in` (table numbers `1`–`500`) and `Takeaway` only (no delivery workflow or online payment integration). Max quantity per order line item is `50`.
- **In-Memory Lockout Cache:** Login throttling uses Django's default `LocMemCache`.
- **Django Admin:** Models are not registered in `resturant/admin.py`; management is handled through the custom UI.
- **Currency & Timezone:** Configured for Indian Rupees (`₹`) and `Asia/Kolkata` timezone (`ResturantManagement/settings.py`).
- **Internal Naming:** The app package (`resturant`) and ingredient model (`Ingrident`) keep their original names to preserve existing migrations.
