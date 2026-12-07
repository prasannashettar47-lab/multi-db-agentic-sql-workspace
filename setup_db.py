import sqlite3

conn = sqlite3.connect("sales.db")
cursor = conn.cursor()

# Enable foreign key constraints in SQLite
cursor.execute("PRAGMA foreign_keys = ON;")

# 1. Customers table
cursor.execute("""
CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    signup_date TEXT NOT NULL
);
""")

# 2. Products table
cursor.execute("""
CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_price REAL NOT NULL
);
""")

# 3. Orders table (links customers and products)
cursor.execute("""
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);
""")

# Insert sample data
cursor.executemany("INSERT OR IGNORE INTO customers VALUES (?, ?, ?, ?);", [
    (1, "Aarav Sharma", "Bengaluru", "2026-01-15"),
    (2, "Priya Nair", "Mumbai", "2026-02-10"),
    (3, "Rohan Verma", "Delhi", "2026-03-05"),
    (4, "Ananya Iyer", "Bengaluru", "2026-04-12")
])

cursor.executemany("INSERT OR IGNORE INTO products VALUES (?, ?, ?, ?);", [
    (101, "Mechanical Keyboard", "Electronics", 4500.00),
    (102, "USB-C Dock", "Accessories", 3200.00),
    (103, "27-inch Monitor", "Electronics", 18500.00),
    (104, "Ergonomic Mouse", "Accessories", 2100.00)
])

cursor.executemany("INSERT OR IGNORE INTO orders VALUES (?, ?, ?, ?, ?);", [
    (1001, 1, 103, 1, "2026-05-01"),
    (1002, 1, 101, 2, "2026-05-03"),
    (1003, 2, 102, 1, "2026-05-10"),
    (1004, 3, 104, 3, "2026-05-15"),
    (1005, 4, 103, 1, "2026-05-20")
])

conn.commit()
conn.close()
print("sales.db created successfully with customers, products, and orders!")