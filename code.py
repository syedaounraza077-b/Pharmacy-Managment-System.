
import hashlib
import os
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk

import psycopg2

APP_NAME = "City Pharmacy"
ADDRESS = "GT Road, Near Askari Bank, Mian Channu"
LOW_STOCK = 10                  
EXPIRY_DAYS = 90                
WIDTH = 42                      
DB = dict(host="localhost", port=5432, dbname="pharmacy_db", user="postgres", password="shah123")   # <-- apna password likhein
SIDE, GREEN, BG, DARK = "#134e4a", "#0f766e", "#f1f5f9", "#042f2e"
TABLES = """CREATE TABLE IF NOT EXISTS users(username VARCHAR(50) PRIMARY KEY, password_hash TEXT NOT NULL, role VARCHAR(10) NOT NULL DEFAULT 'admin');
    CREATE TABLE IF NOT EXISTS medicines(id SERIAL PRIMARY KEY, name VARCHAR(100) NOT NULL, company VARCHAR(100) NOT NULL DEFAULT '',
        price NUMERIC(10,2) NOT NULL CHECK (price >= 0), quantity INTEGER NOT NULL CHECK (quantity >= 0), expiry DATE NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS ux_medicines_name ON medicines (LOWER(name));
    CREATE TABLE IF NOT EXISTS sales(id SERIAL PRIMARY KEY, sale_time TIMESTAMP NOT NULL DEFAULT NOW(), cashier VARCHAR(50) NOT NULL,
        subtotal NUMERIC(12,2) NOT NULL, discount NUMERIC(12,2) NOT NULL, total NUMERIC(12,2) NOT NULL, discount_percent NUMERIC(5,2) NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sale_items(id SERIAL PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id), medicine_name VARCHAR(100) NOT NULL,
        price NUMERIC(10,2) NOT NULL, quantity INTEGER NOT NULL, line_total NUMERIC(12,2) NOT NULL);
    CREATE TABLE IF NOT EXISTS stock_log(id SERIAL PRIMARY KEY, log_time TIMESTAMP NOT NULL DEFAULT NOW(), medicine_name VARCHAR(100) NOT NULL,
        change INTEGER NOT NULL, reason VARCHAR(200) NOT NULL, username VARCHAR(50) NOT NULL);"""

root = content = conn = None    
current_user = ""
cart = {}                      
box = {}                        

# DATABASE 
def connect_database():
    global conn
    try:
        conn = psycopg2.connect(**DB, connect_timeout=5)
    except Exception as error:
        messagebox.showerror("Database error", "Could not connect. Check the password at the top of this file\nand that the database pharmacy_db exists.\n\n" + str(error))
        return False
    run(TABLES)
    if run("SELECT COUNT(*) FROM users", fetch=True)[0][0] == 0:
        run("INSERT INTO users VALUES (%s, %s, 'admin')", ("admin", hash_password("admin123")))
    return True

def run(sql, params=(), fetch=False):
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
        return rows
    except Exception:
        conn.rollback()
        raise

# SMALL HELPERS 
def hash_password(password, salt=None):
    salt = salt or os.urandom(16).hex()
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 100000).hex()

def check_password(password, stored):
    return hash_password(password, stored.split("$")[0]) == stored

def read_number(text, kind):
    try:
        return kind(text.strip())
    except ValueError:
        return None

def read_date(text):
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None

def status_of(expiry, quantity):
    if expiry < date.today():
        return "Expired", "expired"
    if expiry <= date.today() + timedelta(days=EXPIRY_DAYS):
        return "Expiring Soon", "low"
    if quantity <= LOW_STOCK:
        return "Low", "low"
    return "OK", ""

def set_entry(entry, text):
    entry.delete(0, "end")
    entry.insert(0, text)

def receipt_row(label, amount):
    return label.ljust(WIDTH - 11) + format(amount, ".2f").rjust(11)

def make_receipt(sale_id, when, items, subtotal, percent, discount, total):
    n = WIDTH - 25
    lines = ["=" * WIDTH, APP_NAME.center(WIDTH), ADDRESS.center(WIDTH), "=" * WIDTH, "Bill No : " + str(sale_id),
             "Date    : " + when.strftime("%Y-%m-%d %H:%M:%S"), "Cashier : " + current_user, "-" * WIDTH,
             "Item".ljust(n) + "Qty".rjust(4) + "Price".rjust(10) + "Total".rjust(11), "-" * WIDTH]
    for name, qty, price in items:
        lines.append(name[:n].ljust(n) + str(qty).rjust(4) + format(price, ".2f").rjust(10) + format(price * qty, ".2f").rjust(11))
    lines += ["-" * WIDTH, receipt_row("Subtotal", subtotal)]
    if discount > 0:
        lines.append(receipt_row("Discount (" + format(percent, "g") + "%)", -discount))
    return "\n".join(lines + [receipt_row("TOTAL", total), "=" * WIDTH, "Thank you, get well soon!".center(WIDTH)])

def show_receipt(text, sale_id):
    os.makedirs("receipts", exist_ok=True)
    with open("receipts/bill_" + str(sale_id) + ".txt", "w", encoding="utf-8") as f:
        f.write(text)
    window = tk.Toplevel(root)
    window.title("Receipt - Bill #" + str(sale_id) + "  (saved in the receipts folder)")
    receipt = tk.Text(window, width=WIDTH + 4, height=26, font=("Courier New", 10))
    receipt.insert("1.0", text)
    receipt.pack(padx=10, pady=10)

# SCREEN HELPERS 
def make_button(parent, text, command, color=GREEN):
    return tk.Button(parent, text=text, command=command, bg=color, fg="white", activebackground=color, activeforeground="white", relief="flat", padx=14, pady=5)

def make_frame(parent, side="top", fill="x", padx=20, pady=0, bg=BG):
    frame = tk.Frame(parent, bg=bg)
    frame.pack(side=side, fill=fill, expand=(fill == "both"), padx=padx, pady=pady)
    return frame

def make_card(parent, title):
    card = tk.Frame(parent, bg="white", padx=16, pady=16)
    card.pack(side="right", fill="y", padx=(16, 0))
    tk.Label(card, text=title, font=("Segoe UI", 12, "bold"), bg="white", fg=DARK).pack(anchor="w", pady=(0, 8))
    return card

def make_entry(parent, key, width=12, text="", on_key=None):
    box[key] = ttk.Entry(parent, width=width)
    box[key].insert(0, text)
    box[key].pack(side="left", padx=6)
    if on_key is not None:
        box[key].bind("<KeyRelease>", on_key)

def form_entry(parent, key, label, show=""):
    tk.Label(parent, text=label, bg="white").pack(anchor="w")
    box[key] = ttk.Entry(parent, width=26, show=show)
    box[key].pack(fill="x", pady=(0, 8))

def make_table(parent, columns, widths, height=10, side="top"):
    frame = tk.Frame(parent)
    frame.pack(side=side, fill="both", expand=True)
    table = ttk.Treeview(frame, columns=columns, show="headings", height=height)
    for column, width in zip(columns, widths):
        table.heading(column, text=column)
        table.column(column, width=width)
    bar = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=bar.set)
    table.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    table.tag_configure("expired", background="#fecaca")
    table.tag_configure("low", background="#fef08a")
    return table

def fill_table(table, rows, colour=None, use_id=False):
    # colour = (quantity column, expiry column): Status likhta hai aur row ko rang deta hai
    table.delete(*table.get_children())
    for row in rows:
        tag = ""
        if colour is not None:
            status, tag = status_of(row[colour[1]], row[colour[0]])
            row = tuple(row) + (status,)
        table.insert("", "end", iid=str(row[0]) if use_id else None, values=row, tags=(tag,))

def selected_values(table, message=""):
    chosen = table.selection()
    if len(chosen) == 0:
        if message != "":
            messagebox.showinfo("Select", message)
        return None
    return table.item(chosen[0], "values")

def clear_content():
    for widget in content.winfo_children():
        widget.destroy()
    box.clear()

def page_title(text):
    tk.Label(content, text=text, font=("Segoe UI", 20, "bold"), bg=BG, fg=DARK).pack(anchor="w", padx=20, pady=(15, 5))

# LOGIN AND MAIN WINDOW 
def show_login():
    for widget in root.winfo_children():
        widget.destroy()
    canvas = tk.Canvas(root, highlightthickness=0, bg=DARK)
    canvas.pack(fill="both", expand=True)
    picture = os.path.join(os.path.dirname(os.path.abspath(__file__)), "login_bg.png")
    if os.path.exists(picture):
        canvas.image = tk.PhotoImage(file=picture)
        canvas.create_image(0, 0, image=canvas.image, anchor="nw")
    card = tk.Frame(canvas, bg="white", padx=40, pady=30)
    card.place(relx=0.5, rely=0.5, anchor="center")
    tk.Label(card, text=APP_NAME, font=("Segoe UI", 22, "bold"), bg="white", fg=GREEN).pack(pady=(0, 15))
    form_entry(card, "user", "Username")
    form_entry(card, "pass", "Password", "*")
    make_button(card, "Login", do_login).pack(fill="x", pady=(10, 0))
    box["user"].focus_set()
    root.bind("<Return>", do_login)

def do_login(event=None):
    global current_user
    name = box["user"].get().strip()
    rows = run("SELECT password_hash FROM users WHERE username = %s", (name,), fetch=True)
    if len(rows) == 0 or not check_password(box["pass"].get(), rows[0][0]):
        messagebox.showerror("Login failed", "Wrong username or password.")
        return
    current_user = name
    root.unbind("<Return>")
    show_main()

def show_main():
    global content
    for widget in root.winfo_children():
        widget.destroy()
    side = tk.Frame(root, bg=SIDE, width=200)
    side.pack(side="left", fill="y")
    side.pack_propagate(False)
    tk.Label(side, text=APP_NAME, bg=SIDE, fg="white", font=("Segoe UI", 16, "bold")).pack(pady=(25, 2))
    tk.Label(side, text=current_user, bg=SIDE, fg="#99f6e4").pack(pady=(0, 25))
    for text, page in [("Dashboard", show_dashboard), ("Billing", show_billing), ("Medicines", show_medicines),
                       ("Stock", show_stock), ("Reports", show_reports), ("Users", show_users)]:
        make_button(side, text, page).pack(fill="x", padx=12, pady=3)
    make_button(side, "Logout", show_login, "#b91c1c").pack(side="bottom", fill="x", padx=12, pady=15)
    content = tk.Frame(root, bg=BG)
    content.pack(side="right", fill="both", expand=True)
    cart.clear()
    show_dashboard()

# DASHBOARD 
def show_dashboard():
    clear_content()
    page_title("Dashboard")
    limit = date.today() + timedelta(days=EXPIRY_DAYS)
    count = run("SELECT (SELECT COUNT(*) FROM medicines), (SELECT COUNT(*) FROM medicines WHERE quantity <= %s), "
                "(SELECT COUNT(*) FROM medicines WHERE expiry <= %s), "
                "(SELECT COALESCE(SUM(total), 0) FROM sales WHERE sale_time::date = CURRENT_DATE)", (LOW_STOCK, limit), fetch=True)[0]
    cards = make_frame(content, padx=12, pady=10)
    for title, value, color in [("Total Medicines", count[0], GREEN), ("Low Stock Items", count[1], "#ca8a04"),
                                ("Expired / Expiring Soon", count[2], "#dc2626"), ("Today's Sales", "Rs. " + format(float(count[3]), ",.2f"), "#2563eb")]:
        card = make_frame(cards, "left", "none", 8, 0, "white")
        tk.Label(card, text=title, bg="white", fg="#64748b").pack(anchor="w", padx=20, pady=(10, 0))
        tk.Label(card, text=str(value), bg="white", fg=color, font=("Segoe UI", 20, "bold")).pack(anchor="w", padx=20, pady=(0, 10))
    area = make_frame(content, fill="both", pady=(10, 15))
    for title, columns, sql, value, colour in [
            ("Low Stock Medicines", ["Medicine", "Stock"], "SELECT name, quantity, expiry FROM medicines WHERE quantity <= %s ORDER BY quantity", LOW_STOCK, (1, 2)),
            ("Expired / Expiring Soon", ["Medicine", "Expiry"], "SELECT name, expiry, quantity FROM medicines WHERE expiry <= %s ORDER BY expiry", limit, (2, 1))]:
        part = make_frame(area, "left", "both", 6)
        tk.Label(part, text=title, bg=BG, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        fill_table(make_table(part, columns, [250, 100], 14), run(sql, (value,), fetch=True), colour)


# MEDICINES 
def show_medicines():
    clear_content()
    page_title("Medicines")
    bar = make_frame(content, pady=(0, 10))
    tk.Label(bar, text="Search:", bg=BG).pack(side="left")
    make_entry(bar, "search", 32, "", load_medicines)
    body = make_frame(content, fill="both", pady=(0, 15))
    card = make_card(body, "Medicine Details")
    for key, label in [("name", "Name"), ("company", "Company"), ("price", "Price (Rs.)"), ("qty", "Opening stock"), ("expiry", "Expiry (YYYY-MM-DD)")]:
        form_entry(card, key, label)
    for text, command, color in [("Add Medicine", add_medicine, GREEN), ("Update Selected", update_medicine, "#2563eb"),
                                 ("Delete Selected", delete_medicine, "#b91c1c"), ("Clear Form", clear_form, "#64748b")]:
        make_button(card, text, command, color).pack(fill="x", pady=3)
    box["tree"] = make_table(body, ["ID", "Name", "Company", "Price", "Quantity", "Expiry", "Status"], [38, 150, 100, 65, 70, 90, 90], 16, "left")
    box["tree"].bind("<<TreeviewSelect>>", pick_medicine)
    load_medicines()

def load_medicines(event=None):
    text = "%" + box["search"].get().strip() + "%"
    fill_table(box["tree"], run("SELECT id, name, company, price, quantity, expiry FROM medicines "
                                "WHERE name ILIKE %s OR company ILIKE %s ORDER BY name", (text, text), fetch=True), (4, 5))

def pick_medicine(event=None):
    values = selected_values(box["tree"])
    if values is not None:
        for key, value in zip(["name", "company", "price", "qty", "expiry"], values[1:6]):
            set_entry(box[key], value)

def clear_form():
    for key in ["name", "company", "price", "qty", "expiry"]:
        box[key].delete(0, "end")
    box["tree"].selection_remove(box["tree"].selection())

def read_form(need_qty):
    name, price = box["name"].get().strip(), read_number(box["price"].get(), float)
    qty, expiry = read_number(box["qty"].get(), int), read_date(box["expiry"].get())
    if name == "" or price is None or price < 0 or expiry is None or (need_qty and (qty is None or qty < 0)):
        messagebox.showwarning("Check input", "Name, price, expiry (YYYY-MM-DD) and opening stock are required.")
        return None
    return name, box["company"].get().strip(), price, qty, expiry

def add_medicine():
    data = read_form(True)
    if data is None:
        return
    try:
        run("INSERT INTO medicines(name, company, price, quantity, expiry) VALUES (%s, %s, %s, %s, %s)", data)
    except psycopg2.IntegrityError:
        messagebox.showwarning("Duplicate", "This medicine already exists.")
        return
    if data[3] > 0:
        run("INSERT INTO stock_log(medicine_name, change, reason, username) VALUES (%s, %s, %s, %s)", (data[0], data[3], "Opening stock", current_user))
    clear_form()
    load_medicines()

def update_medicine():
    values = selected_values(box["tree"], "Please select a medicine first.")
    if values is None:
        return
    data = read_form(False)
    if data is None:
        return
    try:
        run("UPDATE medicines SET name = %s, company = %s, price = %s, expiry = %s WHERE id = %s", (data[0], data[1], data[2], data[4], values[0]))
    except psycopg2.IntegrityError:
        messagebox.showwarning("Duplicate", "This medicine already exists.")
    load_medicines()

def delete_medicine():
    values = selected_values(box["tree"], "Please select a medicine first.")
    if values is not None and messagebox.askyesno("Delete", "Delete " + values[1] + "?"):
        run("DELETE FROM medicines WHERE id = %s", (values[0],))
        clear_form()
        load_medicines()

# BILLING
def show_billing():
    clear_content()
    page_title("Billing")
    area = make_frame(content, fill="both", pady=(0, 15))
    right = make_card(area, "Cart")
    left = make_frame(area, "left", "both", 0)
    bar = make_frame(left, padx=0, pady=(0, 4))
    tk.Label(bar, text="Search:", bg=BG).pack(side="left")
    make_entry(bar, "search", 24, "", load_bill_medicines)
    box["meds"] = make_table(left, ["ID", "Medicine", "Price", "Stock", "Expiry"], [40, 190, 70, 60, 90], 16)
    box["meds"].bind("<Double-1>", add_to_cart)
    bar = make_frame(left, padx=0, pady=6)
    tk.Label(bar, text="Quantity:", bg=BG).pack(side="left")
    make_entry(bar, "add_qty", 6, "1")
    make_button(bar, "Add to Cart", add_to_cart).pack(side="left")
    box["cart"] = make_table(right, ["ID", "Medicine", "Price", "Qty", "Total"], [35, 130, 60, 40, 65], 10)
    box["cart"].bind("<<TreeviewSelect>>", show_cart_qty)
    bar = make_frame(right, padx=0, pady=6, bg="white")
    make_button(bar, "-", lambda: change_qty("minus"), "#64748b").pack(side="left")
    make_entry(bar, "cart_qty", 4)
    make_button(bar, "+", lambda: change_qty("plus"), "#64748b").pack(side="left")
    make_button(bar, "Set", lambda: change_qty("set"), "#2563eb").pack(side="left", padx=6)
    make_button(bar, "Remove", lambda: change_qty("remove"), "#b91c1c").pack(side="left")
    bar = make_frame(right, padx=0, pady=(0, 6), bg="white")
    tk.Label(bar, text="Discount %:", bg="white").pack(side="left")
    make_entry(bar, "discount", 6, "0", update_totals)
    box["totals"] = tk.Label(right, bg="white", justify="left", font=("Courier New", 11, "bold"))
    box["totals"].pack(anchor="w")
    make_button(right, "Complete Sale", complete_sale, "#16a34a").pack(fill="x", pady=(8, 3))
    make_button(right, "Clear Cart", clear_cart, "#64748b").pack(fill="x")
    load_bill_medicines()
    refresh_cart()

def load_bill_medicines(event=None):
    text = "%" + box["search"].get().strip() + "%"
    fill_table(box["meds"], run("SELECT id, name, price, quantity, expiry FROM medicines WHERE name ILIKE %s ORDER BY name", (text,), fetch=True), (3, 4))

def add_to_cart(event=None):
    values = selected_values(box["meds"])
    qty = read_number(box["add_qty"].get(), int)
    if values is None or qty is None or qty <= 0:
        messagebox.showinfo("Add to cart", "Select a medicine and type a quantity of 1 or more.")
        return
    med_id = int(values[0])
    already = cart[med_id][2] if med_id in cart else 0
    if read_date(values[4]) < date.today():
        messagebox.showwarning("Expired", values[1] + " is expired and cannot be sold.")
    elif already + qty > int(values[3]):
        messagebox.showwarning("Stock", "Only " + values[3] + " in stock.")
    else:
        cart[med_id] = [values[1], float(values[2]), already + qty]
        refresh_cart(med_id)

def cart_totals():
    subtotal = 0
    for name, price, qty in cart.values():
        subtotal += price * qty
    percent = read_number(box["discount"].get(), float)
    if percent is None or percent < 0 or percent > 100:
        percent = 0
    discount = round(subtotal * percent / 100, 2)
    return subtotal, percent, discount, round(subtotal - discount, 2)

def update_totals(event=None):
    subtotal, percent, discount, total = cart_totals()
    box["totals"].config(text="Subtotal : " + format(subtotal, ".2f") + "\nDiscount : " + format(discount, ".2f") + "\nTOTAL    : " + format(total, ".2f"))

def refresh_cart(keep_id=None):
    rows = []
    for med_id in cart:
        name, price, qty = cart[med_id]
        rows.append((med_id, name, format(price, ".2f"), qty, format(price * qty, ".2f")))
    fill_table(box["cart"], rows, use_id=True)
    if keep_id in cart:
        box["cart"].selection_set(str(keep_id))
    update_totals()

def show_cart_qty(event=None):
    values = selected_values(box["cart"])
    if values is not None:
        set_entry(box["cart_qty"], values[3])

def change_qty(how):
    values = selected_values(box["cart"], "Please select an item in the cart first.")
    if values is None:
        return
    med_id = int(values[0])
    qty = read_number(box["cart_qty"].get(), int)
    if how == "plus":
        qty = cart[med_id][2] + 1
    elif how == "minus":
        qty = cart[med_id][2] - 1
    elif how == "remove":
        qty = 0
    if qty is None or qty < 0:
        messagebox.showinfo("Quantity", "Type a whole number in the box first.")
        return
    stock = run("SELECT quantity FROM medicines WHERE id = %s", (med_id,), fetch=True)[0][0]
    if qty > stock:
        messagebox.showwarning("Stock", "Only " + str(stock) + " in stock.")
    elif qty <= 0:
        del cart[med_id]
    else:
        cart[med_id][2] = qty
    refresh_cart(med_id)


def clear_cart():
    cart.clear()
    set_entry(box["discount"], "0")
    refresh_cart()


def complete_sale():
    if len(cart) == 0:
        messagebox.showinfo("Empty cart", "Please add medicines to the cart first.")
        return
    subtotal, percent, discount, total = cart_totals()
    if not messagebox.askyesno("Confirm sale", "Total: Rs. " + format(total, ".2f") + "\n\nComplete this sale?"):
        return
    when, items = datetime.now(), []
    try:
        with conn.cursor() as cur:      # bill, items, stock aur log: sab ek saath save hote hain, warna kuch nahi
            cur.execute("INSERT INTO sales(sale_time, cashier, subtotal, discount, total, discount_percent) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                        (when, current_user, subtotal, discount, total, percent))
            sale_id = cur.fetchone()[0]
            for med_id in cart:
                name, price, qty = cart[med_id]
                cur.execute("UPDATE medicines SET quantity = quantity - %s WHERE id = %s AND quantity >= %s AND expiry >= CURRENT_DATE", (qty, med_id, qty))
                if cur.rowcount == 0:
                    raise Exception(name + " is out of stock or expired.")
                cur.execute("INSERT INTO sale_items(sale_id, medicine_name, price, quantity, line_total) VALUES (%s, %s, %s, %s, %s)",
                            (sale_id, name, price, qty, price * qty))
                cur.execute("INSERT INTO stock_log(medicine_name, change, reason, username) VALUES (%s, %s, %s, %s)",
                            (name, -qty, "Bill #" + str(sale_id), current_user))
                items.append((name, qty, price))
        conn.commit()
    except Exception as error:
        conn.rollback()
        messagebox.showerror("Sale failed", str(error))
        return
    text = make_receipt(sale_id, when, items, subtotal, percent, discount, total)
    cart.clear()
    show_billing()
    show_receipt(text, sale_id)

# STOCK 
def show_stock():
    clear_content()
    page_title("Stock Management")
    top = make_frame(content)
    card = make_card(top, "Change Stock")
    form_entry(card, "qty", "Quantity")
    tk.Label(card, text="Reason (used when removing stock)", bg="white").pack(anchor="w")
    box["reason"] = ttk.Combobox(card, values=["Expired", "Damaged", "Lost", "Returned to supplier"], state="readonly", width=23)
    box["reason"].current(0)
    box["reason"].pack(fill="x", pady=(0, 8))
    make_button(card, "Add Stock", lambda: change_stock(1, "New stock received"), "#16a34a").pack(fill="x", pady=3)
    make_button(card, "Remove Stock", lambda: change_stock(-1, box["reason"].get()), "#b91c1c").pack(fill="x", pady=3)
    box["meds"] = make_table(top, ["ID", "Medicine", "Stock", "Expiry", "Status"], [40, 230, 70, 100, 100], 8, "left")
    tk.Label(content, text="Stock History (last 50)", bg=BG, font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=20, pady=(12, 2))
    box["history"] = make_table(make_frame(content, fill="both", pady=(0, 15)), ["Time", "Medicine", "Change", "Reason", "User"], [150, 230, 80, 250, 100], 9)
    fill_table(box["meds"], run("SELECT id, name, quantity, expiry FROM medicines ORDER BY name", fetch=True), (2, 3))
    fill_table(box["history"], run("SELECT to_char(log_time, 'YYYY-MM-DD HH24:MI'), medicine_name, change, reason, username "
                                   "FROM stock_log ORDER BY id DESC LIMIT 50", fetch=True))

def change_stock(sign, reason):
    values = selected_values(box["meds"])
    qty = read_number(box["qty"].get(), int)
    if values is None or qty is None or qty <= 0:
        messagebox.showwarning("Check input", "Select a medicine and type a quantity of 1 or more.")
        return
    rows = run("UPDATE medicines SET quantity = quantity + %s WHERE id = %s AND quantity + %s >= 0 RETURNING quantity",
               (sign * qty, values[0], sign * qty), fetch=True)
    if len(rows) == 0:
        messagebox.showwarning("Stock", "Not enough stock to remove.")
        return
    run("INSERT INTO stock_log(medicine_name, change, reason, username) VALUES (%s, %s, %s, %s)", (values[1], sign * qty, reason, current_user))
    messagebox.showinfo("Stock updated", values[1] + ": new stock is " + str(rows[0][0]) + ".")
    show_stock()

# REPORTS 
def show_reports():
    clear_content()
    page_title("Sales Reports")
    bar = make_frame(content, pady=5)
    for key, label in [("from", "From:"), ("to", "To:")]:
        tk.Label(bar, text=label, bg=BG).pack(side="left")
        make_entry(bar, key, 12, str(date.today()), suggest_dates)
    make_button(bar, "Show Report", load_report).pack(side="left", padx=10)
    tk.Label(bar, text="Type a few digits (e.g. 2026-12), then pick the date.", bg=BG, fg="#64748b").pack(side="left")
    box["suggest"] = tk.Listbox(content, width=14, activestyle="none", bg="white", relief="solid", bd=1)
    box["suggest"].bind("<<ListboxSelect>>", pick_suggestion)
    box["summary"] = tk.Label(content, bg=BG, font=("Segoe UI", 12, "bold"), fg=DARK)
    box["summary"].pack(anchor="w", padx=20, pady=6)
    area = make_frame(content, fill="both", pady=(0, 15))
    box["bills"] = make_table(area, ["Bill No", "Time", "Cashier", "Subtotal", "Discount", "Total"], [70, 180, 120, 110, 110, 110], 16)
    load_report()

def suggest_dates(event):
    # date ke kuch harf likhne par neeche wo dates aati hain jin din bill bane
    entry, typed = event.widget, event.widget.get().strip()
    box["suggest"].place_forget()
    if typed == "" or event.keysym in ("Return", "Tab", "Escape"):
        return
    days = run("SELECT DISTINCT to_char(sale_time::date, 'YYYY-MM-DD') FROM sales ORDER BY 1 DESC", fetch=True)
    matches = [day[0] for day in days if day[0].startswith(typed) and day[0] != typed][:6]
    if len(matches) == 0:
        return
    box["active"] = entry
    box["suggest"].delete(0, "end")
    for day in matches:
        box["suggest"].insert("end", day)
    box["suggest"].config(height=len(matches))
    box["suggest"].place(x=entry.winfo_rootx() - content.winfo_rootx(), y=entry.winfo_rooty() - content.winfo_rooty() + entry.winfo_height())
    box["suggest"].lift()

def pick_suggestion(event):
    chosen = box["suggest"].curselection()
    if len(chosen) > 0:
        set_entry(box["active"], box["suggest"].get(chosen[0]))
        box["suggest"].place_forget()

def load_report():
    box["suggest"].place_forget()
    start, end = read_date(box["from"].get()), read_date(box["to"].get())
    if start is None or end is None:
        messagebox.showwarning("Date", "Please enter dates like 2026-12-31.")
        return
    period = "sale_time::date BETWEEN %s AND %s"
    fill_table(box["bills"], run("SELECT id, to_char(sale_time, 'YYYY-MM-DD HH24:MI'), cashier, subtotal, discount, total FROM sales WHERE "
                                 + period + " ORDER BY id DESC", (start, end), fetch=True))
    bills, total, discount = run("SELECT COUNT(*), COALESCE(SUM(total), 0), COALESCE(SUM(discount), 0) FROM sales WHERE " + period, (start, end), fetch=True)[0]
    box["summary"].config(text="Bills: " + str(bills) + "     Total sales: Rs. " + format(total, ",.2f") + "     Discounts given: Rs. " + format(discount, ",.2f"))

# USERS 
def show_users():
    clear_content()
    page_title("Users")
    body = make_frame(content, fill="both", pady=(0, 15))
    card = make_card(body, "User Details")
    form_entry(card, "username", "Username")
    form_entry(card, "password", "Password", "*")
    make_button(card, "Add User", add_user).pack(fill="x", pady=3)
    make_button(card, "Delete Selected", delete_user, "#b91c1c").pack(fill="x", pady=3)
    box["users"] = make_table(body, ["Username"], [400], 16, "left")
    fill_table(box["users"], run("SELECT username FROM users ORDER BY username", fetch=True))

def add_user():
    name, password = box["username"].get().strip(), box["password"].get()
    if name == "" or len(password) < 6:
        messagebox.showwarning("Check input", "Username is required and the password needs at least 6 characters.")
        return
    try:
        run("INSERT INTO users VALUES (%s, %s, 'admin')", (name, hash_password(password)))
    except psycopg2.IntegrityError:
        messagebox.showwarning("Duplicate", "This username already exists.")
        return
    show_users()

def delete_user():
    values = selected_values(box["users"], "Please select a user first.")
    if values is not None and values[0] == current_user:
        messagebox.showwarning("Not allowed", "You cannot delete the user you are logged in as.")
    elif values is not None and messagebox.askyesno("Delete", "Delete user " + values[0] + "?"):
        run("DELETE FROM users WHERE username = %s", (values[0],))
        show_users()

# START 
def main():
    global root
    root = tk.Tk()
    root.title(APP_NAME + " - Pharmacy Management System")
    root.geometry("1150x700")
    ttk.Style().theme_use("clam")
    ttk.Style().configure("Treeview", rowheight=26)
    ttk.Style().configure("TEntry", padding=5)
    if connect_database():
        show_login()
        root.mainloop()

if __name__ == "__main__":
    main()
