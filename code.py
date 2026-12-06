
import configparser
import hashlib
import os
import shutil
import subprocess
import sys
import tkinter as tk
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk

try:
    import psycopg2
    import psycopg2.extras
    from psycopg2 import sql
except ImportError:
    _root = tk.Tk()
    _root.withdraw()
    messagebox.showerror(
        "psycopg2 missing",
        "PostgreSQL library install nahi hai.\n\nTerminal mein ye chalayein:\n"
        "pip install psycopg2-binary",
    )
    sys.exit(1)

try:
    import win32print          # Windows par thermal printer ke liye (pip install pywin32)
except ImportError:
    win32print = None

# ============================ SETTINGS ============================
APP_NAME = "My Pharmacy"          # Apni dukaan ka naam
LOW_STOCK_LIMIT = 10              # Is se kam ya barabar stock = "Low"
EXPIRY_WARNING_DAYS = 90          # Itne din mein expire hone wali dawai alert mein
CONFIG_FILE = "config.ini"        # Database ki settings yahan save hoti hain
RECEIPT_FOLDER = "receipts"       # Har bill ki receipt yahan save hoti hai
DEFAULT_DB = {
    "host": "localhost",
    "port": "5432",
    "dbname": "pharmacy_db",
    "user": "postgres",
    "password": "",
}

DEFAULT_PRINTER = {"name": "", "paper": "80mm", "auto_print": "yes"}
BACKUP_FOLDER = "backups"         # Har din ka backup (CSV files) yahan banta hai
BACKUP_KEEP = 30                  # Itne purane backups rakhe jayenge
BACKUP_TABLES = ["users", "medicines", "sales", "sale_items", "stock_log"]

C = {  # colors
    "bg": "#f1f5f9", "card": "#ffffff", "border": "#e2e8f0",
    "side": "#134e4a", "side_hover": "#0f766e", "side_text": "#ccfbf1",
    "primary": "#0f766e", "primary_dark": "#115e59",
    "danger": "#dc2626", "danger_dark": "#b91c1c",
    "neutral": "#64748b", "neutral_dark": "#475569",
    "text": "#0f172a", "muted": "#64748b", "select": "#99f6e4",
    "expired": "#fee2e2", "low": "#fef3c7",
}


# ============================ HELPERS ============================
def money(value):
    return f"Rs. {float(value):,.2f}"


def parse_float(text, label, minimum=0.0):
    try:
        value = float(str(text).strip())
    except ValueError:
        raise ValueError(f"{label} must be a number.") from None
    if value < minimum:
        raise ValueError(f"{label} cannot be less than {minimum:g}.")
    return value


def parse_int(text, label, minimum=0):
    try:
        value = int(str(text).strip())
    except ValueError:
        raise ValueError(f"{label} must be a whole number.") from None
    if value < minimum:
        raise ValueError(f"{label} cannot be less than {minimum}.")
    return value


def parse_date(text, label):
    try:
        return datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"{label} must be in YYYY-MM-DD format (e.g. 2027-12-31).") from None


def hash_password(password, salt=None):
    """Password seedha save nahi hota, uska salted hash save hota hai."""
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), 100_000
    ).hex()
    return f"{salt}${digest}"


def check_password(password, stored):
    salt = stored.split("$")[0]
    return hash_password(password, salt) == stored


def medicine_status(row):
    if row["expiry"] < date.today():
        return "Expired", ("expired",)
    if row["quantity"] <= LOW_STOCK_LIMIT:
        return "Low", ("low",)
    return "OK", ()


def build_receipt(sale_id, cashier, when, items, subtotal, discount, total,
                  discount_percent=0, width=None):
    w = width or receipt_width()
    line, dash = "=" * w, "-" * w
    out = [
        line, APP_NAME.center(w), line,
        f"Bill No : {sale_id}",
        f"Date    : {when.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Cashier : {cashier}",
        dash,
    ]
    if w >= 40:                                   # 80mm paper
        name_w = w - 24
        out += [f"{'Item':<{name_w}}{'Qty':>5}{'Price':>8}{'Total':>11}", dash]
        for i in items:
            out.append(f"{i['name'][:name_w - 1]:<{name_w}}{i['qty']:>5}"
                       f"{i['price']:>8.2f}{i['price'] * i['qty']:>11.2f}")
    else:                                         # 58mm paper: do line per item
        out += ["Item", dash]
        for i in items:
            out.append(i["name"][:w])
            out.append(f"  {i['qty']} x {i['price']:.2f}".ljust(w - 10)
                       + f"{i['price'] * i['qty']:>10.2f}")
    label_w = w - 11
    out.append(dash)
    out.append(f"{'Subtotal':<{label_w}}{float(subtotal):>11.2f}")
    if float(discount) > 0:
        label = f"Discount ({float(discount_percent):g}%)"
        out.append(f"{label:<{label_w}}{-float(discount):>11.2f}")
    out += [f"{'TOTAL':<{label_w}}{float(total):>11.2f}", line,
            "Thank you, get well soon!".center(w)]
    return "\n".join(out)


def save_receipt(sale_id, text):
    os.makedirs(RECEIPT_FOLDER, exist_ok=True)
    path = os.path.join(RECEIPT_FOLDER, f"bill_{sale_id}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def escpos_bytes(text):
    """ESC/POS commands: printer reset + text + paper feed + cut."""
    return b"\x1b@" + text.encode("cp437", errors="replace") + b"\n\n\n\n\n" + b"\x1dV\x42\x00"


def list_printers():
    if win32print is None:
        return []
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return [p[2] for p in win32print.EnumPrinters(flags)]


def print_thermal(text):
    """Receipt seedha thermal printer ko bhejta hai (RAW / ESC-POS)."""
    cfg = load_printer_config()
    data = escpos_bytes(text)
    name = cfg["name"].strip()
    if win32print is not None:                       # Windows
        printer = name or win32print.GetDefaultPrinter()
        handle = win32print.OpenPrinter(printer)
        try:
            win32print.StartDocPrinter(handle, 1, ("Pharmacy Receipt", None, "RAW"))
            try:
                win32print.StartPagePrinter(handle)
                win32print.WritePrinter(handle, data)
                win32print.EndPagePrinter(handle)
            finally:
                win32print.EndDocPrinter(handle)
        finally:
            win32print.ClosePrinter(handle)
        return
    if sys.platform.startswith("win"):
        raise RuntimeError("Thermal printing ke liye pehle ye chalayein:  pip install pywin32")
    command = ["lp", "-o", "raw"] + (["-d", name] if name else [])   # Linux / Mac
    subprocess.run(command, input=data, check=True)


def backup_exists_today():
    if not os.path.isdir(BACKUP_FOLDER):
        return False
    today = date.today().isoformat()
    return any(name.startswith(today) for name in os.listdir(BACKUP_FOLDER))


def make_backup(db):
    """Saari tables CSV files mein export karta hai (Excel mein bhi khul jati hain)."""
    folder = os.path.join(BACKUP_FOLDER, datetime.now().strftime("%Y-%m-%d_%H%M%S"))
    os.makedirs(folder, exist_ok=True)
    try:
        with db.conn.cursor() as cur:
            for table in BACKUP_TABLES:
                with open(os.path.join(folder, f"{table}.csv"), "w",
                          encoding="utf-8", newline="") as f:
                    cur.copy_expert(f"COPY (SELECT * FROM {table}) TO STDOUT WITH CSV HEADER", f)
    finally:
        db.conn.rollback()          # sirf parha hai, transaction band kar dete hain
    old = sorted(d for d in os.listdir(BACKUP_FOLDER)
                 if os.path.isdir(os.path.join(BACKUP_FOLDER, d)))
    for name in old[:-BACKUP_KEEP]:
        shutil.rmtree(os.path.join(BACKUP_FOLDER, name), ignore_errors=True)
    return folder


# ============================ CONFIG ============================
def _read_config():
    cfg = configparser.ConfigParser(interpolation=None)
    if os.path.exists(CONFIG_FILE):
        cfg.read(CONFIG_FILE, encoding="utf-8")
    return cfg


def _load_section(section, defaults):
    data = dict(defaults)
    cfg = _read_config()
    if cfg.has_section(section):
        data.update(dict(cfg[section]))
    return data


def _save_section(section, data):
    cfg = _read_config()
    cfg[section] = {k: str(v) for k, v in data.items()}
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        cfg.write(f)


def load_db_config():
    return _load_section("database", DEFAULT_DB)


def save_db_config(data):
    _save_section("database", data)


def load_printer_config():
    return _load_section("printer", DEFAULT_PRINTER)


def save_printer_config(data):
    _save_section("printer", data)


def receipt_width():
    return 32 if load_printer_config()["paper"] == "58mm" else 42


# ============================ DATABASE ============================
def conn_params(cfg, dbname=None):
    return dict(
        host=cfg["host"], port=int(cfg["port"]), dbname=dbname or cfg["dbname"],
        user=cfg["user"], password=cfg["password"], connect_timeout=5,
    )


def ensure_database(cfg):
    """Agar database maujood nahi to bana deta hai."""
    try:
        psycopg2.connect(**conn_params(cfg)).close()
        return
    except psycopg2.OperationalError as first_error:
        try:
            admin = psycopg2.connect(**conn_params(cfg, dbname="postgres"))
            admin.autocommit = True
            with admin.cursor() as cur:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cfg["dbname"])))
            admin.close()
        except psycopg2.Error:
            raise first_error from None


class Database:
    def __init__(self, cfg):
        self.conn = psycopg2.connect(**conn_params(cfg))

    @contextmanager
    def transaction(self):
        """Sab kuch ek saath save hota hai, error aaye to sab wapas (rollback)."""
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            yield cur
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            cur.close()

    def run(self, query, params=None, fetch="all"):
        with self.transaction() as cur:
            cur.execute(query, params)
            if fetch == "all":
                return cur.fetchall()
            if fetch == "one":
                return cur.fetchone()
        return None

    def init_schema(self):
        self.run(
            """
            CREATE TABLE IF NOT EXISTS users(
                username VARCHAR(50) PRIMARY KEY,
                password_hash TEXT NOT NULL,
                role VARCHAR(10) NOT NULL CHECK (role IN ('admin', 'cashier'))
            );
            CREATE TABLE IF NOT EXISTS medicines(
                id SERIAL PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                company VARCHAR(100) NOT NULL DEFAULT '',
                price NUMERIC(10,2) NOT NULL CHECK (price >= 0),
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                expiry DATE NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ux_medicines_name ON medicines (LOWER(name));
            CREATE TABLE IF NOT EXISTS sales(
                id SERIAL PRIMARY KEY,
                sale_time TIMESTAMP NOT NULL DEFAULT NOW(),
                cashier VARCHAR(50) NOT NULL,
                subtotal NUMERIC(12,2) NOT NULL,
                discount NUMERIC(12,2) NOT NULL,
                total NUMERIC(12,2) NOT NULL
            );
            ALTER TABLE sales ADD COLUMN IF NOT EXISTS discount_percent NUMERIC(5,2) NOT NULL DEFAULT 0;
            CREATE TABLE IF NOT EXISTS sale_items(
                id SERIAL PRIMARY KEY,
                sale_id INTEGER NOT NULL REFERENCES sales(id),
                medicine_name VARCHAR(100) NOT NULL,
                price NUMERIC(10,2) NOT NULL,
                quantity INTEGER NOT NULL,
                line_total NUMERIC(12,2) NOT NULL
            );
            CREATE TABLE IF NOT EXISTS stock_log(
                id SERIAL PRIMARY KEY,
                log_time TIMESTAMP NOT NULL DEFAULT NOW(),
                medicine_name VARCHAR(100) NOT NULL,
                change INTEGER NOT NULL,
                reason VARCHAR(200) NOT NULL,
                username VARCHAR(50) NOT NULL
            );
            """,
            fetch=None,
        )
        if self.run("SELECT COUNT(*) AS n FROM users", fetch="one")["n"] == 0:
            self.run(
                "INSERT INTO users VALUES (%s, %s, %s)",
                ("admin", hash_password("admin123"), "admin"),
                fetch=None,
            )

    def search_medicines(self, term=""):
        like = f"%{term.strip()}%"
        return self.run(
            "SELECT * FROM medicines WHERE name ILIKE %s OR company ILIKE %s ORDER BY name",
            (like, like),
        )

    def save_sale(self, cashier, items, subtotal, discount_percent, discount, total):
        """Bill, bill ki items, stock kam karna aur stock log: sab ek transaction mein."""
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO sales(cashier, subtotal, discount_percent, discount, total) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id, sale_time",
                (cashier, subtotal, discount_percent, discount, total),
            )
            sale = cur.fetchone()
            for item in items:
                cur.execute(
                    "UPDATE medicines SET quantity = quantity - %s "
                    "WHERE id = %s AND quantity >= %s",
                    (item["qty"], item["id"], item["qty"]),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Not enough stock for {item['name']}.")
                cur.execute(
                    "INSERT INTO sale_items(sale_id, medicine_name, price, quantity, line_total) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (sale["id"], item["name"], item["price"], item["qty"],
                     round(item["price"] * item["qty"], 2)),
                )
                cur.execute(
                    "INSERT INTO stock_log(medicine_name, change, reason, username) "
                    "VALUES (%s, %s, %s, %s)",
                    (item["name"], -item["qty"], f"Bill #{sale['id']}", cashier),
                )
        return sale["id"], sale["sale_time"]


# ============================ STYLE & WIDGET HELPERS ============================
def setup_style(root):
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", font=("Segoe UI", 10), background=C["bg"], foreground=C["text"])
    s.configure("TFrame", background=C["bg"])
    s.configure("Card.TFrame", background=C["card"])
    s.configure("TLabel", background=C["bg"], foreground=C["text"])
    s.configure("Card.TLabel", background=C["card"])
    s.configure("Title.TLabel", font=("Segoe UI", 18, "bold"), foreground=C["primary_dark"])
    s.configure("CardTitle.TLabel", font=("Segoe UI", 12, "bold"), background=C["card"],
                foreground=C["primary_dark"])
    s.configure("CardBig.TLabel", font=("Segoe UI", 14, "bold"), background=C["card"],
                foreground=C["primary_dark"])
    s.configure("TEntry", padding=5)
    s.configure("TCombobox", padding=5)
    s.configure("Treeview", rowheight=28, background="white", fieldbackground="white",
                borderwidth=0)
    s.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"), background=C["primary"],
                foreground="white", relief="flat", padding=6)
    s.map("Treeview.Heading", background=[("active", C["primary_dark"])])
    s.map("Treeview", background=[("selected", C["select"])],
          foreground=[("selected", C["text"])])
    for name, color, hover in (
        ("Primary", C["primary"], C["primary_dark"]),
        ("Danger", C["danger"], C["danger_dark"]),
        ("Neutral", C["neutral"], C["neutral_dark"]),
    ):
        s.configure(f"{name}.TButton", background=color, foreground="white",
                    font=("Segoe UI", 10, "bold"), padding=(14, 8), borderwidth=0)
        s.map(f"{name}.TButton", background=[("active", hover)])


def make_table(parent, columns, height=12):
    """columns = [(id, heading, width, anchor), ...]"""
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings",
                        height=height, selectmode="browse")
    for cid, heading, width, anchor in columns:
        tree.heading(cid, text=heading)
        tree.column(cid, width=width, anchor=anchor)
    bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    tree.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    tree.tag_configure("expired", background=C["expired"])
    tree.tag_configure("low", background=C["low"])
    return frame, tree


def fill_table(tree, rows):
    """rows = [(iid_or_None, values, tags), ...]"""
    tree.delete(*tree.get_children())
    for iid, values, tags in rows:
        tree.insert("", "end", iid=iid, values=values, tags=tags)


def card_frame(parent):
    return tk.Frame(parent, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)


def center_window(win, width, height):
    win.update_idletasks()
    x = (win.winfo_screenwidth() - width) // 2
    y = (win.winfo_screenheight() - height) // 2
    win.geometry(f"{width}x{height}+{x}+{y}")


# ============================ DIALOGS ============================
class DbSettingsDialog(tk.Toplevel):
    def __init__(self, parent, cfg, error):
        super().__init__(parent)
        self.title("Database Settings")
        self.configure(bg=C["bg"])
        self.resizable(False, False)
        self.transient(parent)
        self.saved = False
        self.vars = {}

        frame = ttk.Frame(self, padding=20)
        frame.pack()
        ttk.Label(frame, text="Could not connect to PostgreSQL",
                  style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        tk.Label(frame, text=error.strip()[:300], fg=C["danger"], bg=C["bg"], wraplength=400,
                 justify="left").grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 12))
        fields = [("host", "Host"), ("port", "Port"), ("dbname", "Database name"),
                  ("user", "User"), ("password", "Password")]
        for r, (key, label) in enumerate(fields, start=2):
            ttk.Label(frame, text=label).grid(row=r, column=0, sticky="w", pady=4)
            var = tk.StringVar(value=cfg[key])
            ttk.Entry(frame, textvariable=var, width=30,
                      show="*" if key == "password" else "").grid(row=r, column=1, pady=4)
            self.vars[key] = var
        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=2, pady=(14, 0), sticky="e")
        ttk.Button(buttons, text="Quit", style="Neutral.TButton",
                   command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="Save & Retry", style="Primary.TButton",
                   command=self.save).pack(side="right")
        center_window(self, 460, 430)
        self.grab_set()

    def save(self):
        data = {k: v.get().strip() for k, v in self.vars.items()}
        data["password"] = self.vars["password"].get()
        save_db_config(data)
        self.saved = True
        self.destroy()


class PrinterSettingsDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Printer Settings")
        self.configure(bg=C["bg"])
        self.resizable(False, False)
        self.transient(parent)
        cfg = load_printer_config()
        frame = ttk.Frame(self, padding=20)
        frame.pack()
        ttk.Label(frame, text="Thermal Printer", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ttk.Label(frame, text="Printer").grid(row=1, column=0, sticky="w", pady=5)
        self.name_var = tk.StringVar(value=cfg["name"])
        ttk.Combobox(frame, textvariable=self.name_var, values=list_printers(),
                     width=34).grid(row=1, column=1, padx=(10, 0), pady=5)
        ttk.Label(frame, text="Paper width").grid(row=2, column=0, sticky="w", pady=5)
        self.paper_var = tk.StringVar(value=cfg["paper"])
        ttk.Combobox(frame, textvariable=self.paper_var, values=["80mm", "58mm"],
                     state="readonly", width=34).grid(row=2, column=1, padx=(10, 0), pady=5)
        self.auto_var = tk.BooleanVar(value=cfg["auto_print"] == "yes")
        ttk.Checkbutton(frame, text="Print receipt automatically after every sale",
                        variable=self.auto_var).grid(row=3, column=0, columnspan=2,
                                                     sticky="w", pady=8)
        note = "Printer ka naam khali chhor dein to Windows ka default printer use hoga."
        if win32print is None and sys.platform.startswith("win"):
            note = "pywin32 install nahi hai. Terminal mein chalayein: pip install pywin32"
        tk.Label(frame, text=note, bg=C["bg"], fg=C["muted"], wraplength=380,
                 justify="left").grid(row=4, column=0, columnspan=2, sticky="w")
        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Test Print", style="Neutral.TButton",
                   command=self.test).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Save", style="Primary.TButton",
                   command=self.save).pack(side="left")
        center_window(self, 500, 330)
        self.grab_set()

    def save(self, close=True):
        save_printer_config({
            "name": self.name_var.get().strip(),
            "paper": self.paper_var.get(),
            "auto_print": "yes" if self.auto_var.get() else "no",
        })
        if close:
            self.destroy()

    def test(self):
        self.save(close=False)
        width = receipt_width()
        text = "\n".join(["=" * width, APP_NAME.center(width), "Printer test OK".center(width),
                          datetime.now().strftime("%Y-%m-%d %H:%M").center(width), "=" * width])
        try:
            print_thermal(text)
        except Exception as e:
            messagebox.showerror("Printer error", f"Could not print:\n{e}", parent=self)


class ChangePasswordDialog(tk.Toplevel):
    def __init__(self, parent, db, username):
        super().__init__(parent)
        self.db, self.username = db, username
        self.title("Change Password")
        self.configure(bg=C["bg"])
        self.resizable(False, False)
        self.transient(parent)
        frame = ttk.Frame(self, padding=20)
        frame.pack()
        self.vars = {}
        for r, (key, label) in enumerate(
            [("old", "Current password"), ("new", "New password"), ("again", "Confirm new password")]
        ):
            ttk.Label(frame, text=label).grid(row=r, column=0, sticky="w", pady=5)
            var = tk.StringVar()
            ttk.Entry(frame, textvariable=var, show="*", width=26).grid(row=r, column=1, pady=5, padx=(10, 0))
            self.vars[key] = var
        ttk.Button(frame, text="Change Password", style="Primary.TButton",
                   command=self.submit).grid(row=3, column=0, columnspan=2, pady=(14, 0), sticky="e")
        center_window(self, 400, 210)
        self.grab_set()

    def submit(self):
        old, new, again = (self.vars[k].get() for k in ("old", "new", "again"))
        row = self.db.run("SELECT password_hash FROM users WHERE username = %s",
                          (self.username,), fetch="one")
        if not row or not check_password(old, row["password_hash"]):
            messagebox.showerror("Error", "Current password is wrong.", parent=self)
            return
        if len(new) < 4:
            messagebox.showwarning("Weak password", "Password must be at least 4 characters.", parent=self)
            return
        if new != again:
            messagebox.showwarning("Mismatch", "New passwords do not match.", parent=self)
            return
        self.db.run("UPDATE users SET password_hash = %s WHERE username = %s",
                    (hash_password(new), self.username), fetch=None)
        messagebox.showinfo("Done", "Password changed.", parent=self)
        self.destroy()


class ReceiptWindow(tk.Toplevel):
    def __init__(self, parent, text, path=None):
        super().__init__(parent)
        self.title("Receipt")
        self.configure(bg=C["bg"])
        self.text = text
        box = tk.Text(self, font=("Courier New", 10), width=48, height=24, relief="flat",
                      padx=12, pady=12)
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.pack(padx=14, pady=(14, 8))
        row = ttk.Frame(self)
        row.pack(pady=(0, 10))
        ttk.Button(row, text="Print", style="Primary.TButton",
                   command=self.print_receipt).pack(side="left", padx=4)
        ttk.Button(row, text="Close", style="Neutral.TButton",
                   command=self.destroy).pack(side="left", padx=4)
        if path:
            tk.Label(self, text=f"Saved: {path}", bg=C["bg"], fg=C["muted"]).pack(pady=(0, 10))
        center_window(self, 480, 560)

    def print_receipt(self):
        try:
            print_thermal(self.text)
        except Exception as e:
            messagebox.showerror("Printer error", f"Could not print:\n{e}", parent=self)
        else:
            messagebox.showinfo("Printed", "Receipt sent to the printer.", parent=self)


# ============================ PAGES ============================
class Page(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=20)
        self.app = app
        self.db = app.db

    def header(self, text):
        ttk.Label(self, text=text, style="Title.TLabel").pack(anchor="w", pady=(0, 12))

    def refresh(self):
        pass


class DashboardPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.header("Dashboard")
        cards = ttk.Frame(self)
        cards.pack(fill="x")
        self.vars = {}
        specs = [("meds", "Total Medicines", C["primary"]),
                 ("low", "Low Stock Items", "#d97706"),
                 ("exp", "Expired / Expiring Soon", C["danger"]),
                 ("sales", "Today's Sales", "#2563eb")]
        for i, (key, title, color) in enumerate(specs):
            card = card_frame(cards)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 12, 0))
            cards.columnconfigure(i, weight=1)
            tk.Frame(card, bg=color, height=4).pack(fill="x")
            tk.Label(card, text=title, bg=C["card"], fg=C["muted"]).pack(anchor="w", padx=14, pady=(10, 0))
            var = tk.StringVar(value="0")
            tk.Label(card, textvariable=var, bg=C["card"], fg=color,
                     font=("Segoe UI", 22, "bold")).pack(anchor="w", padx=14, pady=(0, 12))
            self.vars[key] = var

        lists = ttk.Frame(self)
        lists.pack(fill="both", expand=True, pady=(18, 0))
        lists.columnconfigure((0, 1), weight=1, uniform="half")
        lists.rowconfigure(1, weight=1)
        ttk.Label(lists, text="Low stock", style="CardTitle.TLabel", background=C["bg"]).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        ttk.Label(lists, text="Expired / expiring soon", style="CardTitle.TLabel",
                  background=C["bg"]).grid(row=0, column=1, sticky="w", padx=(12, 0), pady=(0, 6))
        f1, self.low_tree = make_table(
            lists, [("name", "Medicine", 200, "w"), ("qty", "Stock", 70, "center")], height=8)
        f1.grid(row=1, column=0, sticky="nsew")
        f2, self.exp_tree = make_table(
            lists, [("name", "Medicine", 160, "w"), ("qty", "Stock", 60, "center"),
                    ("expiry", "Expiry", 100, "center")], height=8)
        f2.grid(row=1, column=1, sticky="nsew", padx=(12, 0))

    def refresh(self):
        limit = date.today() + timedelta(days=EXPIRY_WARNING_DAYS)
        total = self.db.run("SELECT COUNT(*) AS n FROM medicines", fetch="one")["n"]
        low = self.db.run(
            "SELECT name, quantity FROM medicines WHERE quantity <= %s ORDER BY quantity, name",
            (LOW_STOCK_LIMIT,))
        expiring = self.db.run(
            "SELECT name, quantity, expiry FROM medicines WHERE expiry <= %s ORDER BY expiry, name",
            (limit,))
        sales = self.db.run(
            "SELECT COALESCE(SUM(total), 0) AS t FROM sales WHERE sale_time::date = %s",
            (date.today(),), fetch="one")["t"]
        self.vars["meds"].set(str(total))
        self.vars["low"].set(str(len(low)))
        self.vars["exp"].set(str(len(expiring)))
        self.vars["sales"].set(money(sales))
        fill_table(self.low_tree, [(None, (r["name"], r["quantity"]), ("low",)) for r in low])
        today = date.today()
        fill_table(self.exp_tree, [
            (None, (r["name"], r["quantity"], r["expiry"]),
             ("expired",) if r["expiry"] < today else ("low",))
            for r in expiring])


class MedicinesPage(Page):
    COLUMNS = [("id", "ID", 50, "center"), ("name", "Name", 200, "w"),
               ("company", "Company", 140, "w"), ("price", "Price", 90, "e"),
               ("qty", "Stock", 70, "center"), ("expiry", "Expiry", 100, "center"),
               ("status", "Status", 80, "center")]

    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.rows = {}
        self.selected_id = None
        self.header("Medicines")
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 10))
        ttk.Label(bar, text="Search:").pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search_var, width=32).pack(side="left", padx=8)
        self.search_var.trace_add("write", lambda *_: self.refresh())

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        if app.role == "admin":
            self.build_form(body)
        frame, self.tree = make_table(body, self.COLUMNS, height=16)
        frame.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

    def build_form(self, parent):
        card = card_frame(parent)
        card.pack(side="right", fill="y", padx=(16, 0))
        inner = ttk.Frame(card, style="Card.TFrame", padding=16)
        inner.pack()
        ttk.Label(inner, text="Medicine Details", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))
        self.vars, self.entries = {}, {}
        for key, label in [("name", "Name"), ("company", "Company"), ("price", "Price (Rs.)"),
                           ("quantity", "Opening stock"), ("expiry", "Expiry (YYYY-MM-DD)")]:
            ttk.Label(inner, text=label, style="Card.TLabel").pack(anchor="w")
            var = tk.StringVar()
            entry = ttk.Entry(inner, textvariable=var, width=28)
            entry.pack(fill="x", pady=(0, 8))
            self.vars[key], self.entries[key] = var, entry
        for text, style, cmd in [("Add Medicine", "Primary", self.add),
                                 ("Update Selected", "Neutral", self.update),
                                 ("Delete Selected", "Danger", self.delete),
                                 ("Clear Form", "Neutral", self.clear_form)]:
            ttk.Button(inner, text=text, style=f"{style}.TButton", command=cmd).pack(fill="x", pady=3)
        ttk.Label(inner, text="Stock badhane/kam karne ke liye\n'Stock' page use karein.",
                  style="Card.TLabel", foreground=C["muted"]).pack(pady=(10, 0))

    def refresh(self):
        rows = self.db.search_medicines(self.search_var.get())
        self.rows = {r["id"]: r for r in rows}
        table = []
        for r in rows:
            status, tags = medicine_status(r)
            table.append((str(r["id"]),
                          (r["id"], r["name"], r["company"], f"{r['price']:.2f}",
                           r["quantity"], r["expiry"], status), tags))
        fill_table(self.tree, table)

    def on_select(self, _event=None):
        if self.app.role != "admin":
            return
        selected = self.tree.selection()
        if not selected:
            return
        row = self.rows[int(selected[0])]
        self.selected_id = row["id"]
        self.entries["quantity"].configure(state="normal")
        for key in ("name", "company", "price", "quantity", "expiry"):
            self.vars[key].set(str(row[key] if key != "price" else f"{row['price']:.2f}"))
        self.entries["quantity"].configure(state="readonly")

    def clear_form(self):
        self.selected_id = None
        self.entries["quantity"].configure(state="normal")
        for var in self.vars.values():
            var.set("")
        self.tree.selection_remove(*self.tree.selection())

    def read_form(self):
        name = self.vars["name"].get().strip()
        if not name:
            raise ValueError("Please enter the medicine name.")
        company = self.vars["company"].get().strip()
        price = parse_float(self.vars["price"].get(), "Price")
        expiry = parse_date(self.vars["expiry"].get(), "Expiry date")
        return name, company, price, expiry

    def add(self):
        if self.selected_id is not None:
            messagebox.showinfo("Add Medicine", "Pehle 'Clear Form' dabayein, phir nayi dawai likhein.")
            return
        try:
            name, company, price, expiry = self.read_form()
            qty = parse_int(self.vars["quantity"].get() or "0", "Opening stock")
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        try:
            with self.db.transaction() as cur:
                cur.execute(
                    "INSERT INTO medicines(name, company, price, quantity, expiry) "
                    "VALUES (%s, %s, %s, %s, %s)", (name, company, price, qty, expiry))
                if qty > 0:
                    cur.execute(
                        "INSERT INTO stock_log(medicine_name, change, reason, username) "
                        "VALUES (%s, %s, %s, %s)", (name, qty, "Opening stock", self.app.user))
        except psycopg2.IntegrityError:
            messagebox.showwarning("Duplicate", "A medicine with this name already exists.")
            return
        self.clear_form()
        self.refresh()

    def update(self):
        if self.selected_id is None:
            messagebox.showinfo("Update", "Please select a medicine from the table first.")
            return
        try:
            name, company, price, expiry = self.read_form()
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        try:
            self.db.run(
                "UPDATE medicines SET name=%s, company=%s, price=%s, expiry=%s WHERE id=%s",
                (name, company, price, expiry, self.selected_id), fetch=None)
        except psycopg2.IntegrityError:
            messagebox.showwarning("Duplicate", "A medicine with this name already exists.")
            return
        self.clear_form()
        self.refresh()

    def delete(self):
        if self.selected_id is None:
            messagebox.showinfo("Delete", "Please select a medicine from the table first.")
            return
        name = self.rows[self.selected_id]["name"]
        if messagebox.askyesno("Delete", f"Delete '{name}'? Old bills will stay safe."):
            self.db.run("DELETE FROM medicines WHERE id = %s", (self.selected_id,), fetch=None)
            self.clear_form()
            self.refresh()


class StockPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.options = {}
        self.header("Stock Management")
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)

        card = card_frame(body)
        card.pack(side="left", fill="y", padx=(0, 16))
        inner = ttk.Frame(card, style="Card.TFrame", padding=16)
        inner.pack()
        ttk.Label(inner, text="Update Stock", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))
        ttk.Label(inner, text="Medicine", style="Card.TLabel").pack(anchor="w")
        self.med_var = tk.StringVar()
        self.combo = ttk.Combobox(inner, textvariable=self.med_var, state="readonly", width=34)
        self.combo.pack(fill="x", pady=(0, 8))
        ttk.Label(inner, text="Quantity", style="Card.TLabel").pack(anchor="w")
        self.qty_var = tk.StringVar(value="1")
        ttk.Entry(inner, textvariable=self.qty_var).pack(fill="x", pady=(0, 8))
        ttk.Label(inner, text="Reason (for removing stock)", style="Card.TLabel").pack(anchor="w")
        self.reason_var = tk.StringVar()
        ttk.Combobox(inner, textvariable=self.reason_var, width=34,
                     values=["Expired", "Damaged", "Returned to supplier", "Stock correction"]
                     ).pack(fill="x", pady=(0, 12))
        ttk.Button(inner, text="Add Stock", style="Primary.TButton",
                   command=self.add_stock).pack(fill="x", pady=3)
        ttk.Button(inner, text="Remove Stock", style="Danger.TButton",
                   command=self.remove_stock).pack(fill="x", pady=3)

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)
        ttk.Label(right, text="Recent stock history", style="CardTitle.TLabel",
                  background=C["bg"]).pack(anchor="w", pady=(0, 6))
        frame, self.tree = make_table(
            right, [("time", "Time", 150, "w"), ("name", "Medicine", 170, "w"),
                    ("change", "Change", 70, "center"), ("reason", "Reason", 150, "w"),
                    ("user", "User", 90, "w")], height=16)
        frame.pack(fill="both", expand=True)

    def refresh(self):
        meds = self.db.run("SELECT id, name, quantity FROM medicines ORDER BY name")
        self.options = {f"{m['id']} - {m['name']} (stock: {m['quantity']})": m["id"] for m in meds}
        self.combo.configure(values=list(self.options))
        self.med_var.set("")
        logs = self.db.run("SELECT * FROM stock_log ORDER BY id DESC LIMIT 50")
        fill_table(self.tree, [
            (None, (l["log_time"].strftime("%Y-%m-%d %H:%M"), l["medicine_name"],
                    f"{l['change']:+d}", l["reason"], l["username"]), ()) for l in logs])

    def read_inputs(self):
        if self.med_var.get() not in self.options:
            raise ValueError("Please choose a medicine.")
        return self.options[self.med_var.get()], parse_int(self.qty_var.get(), "Quantity", 1)

    def add_stock(self):
        try:
            med_id, qty = self.read_inputs()
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        with self.db.transaction() as cur:
            cur.execute("UPDATE medicines SET quantity = quantity + %s WHERE id = %s "
                        "RETURNING name, quantity", (qty, med_id))
            med = cur.fetchone()
            cur.execute("INSERT INTO stock_log(medicine_name, change, reason, username) "
                        "VALUES (%s, %s, %s, %s)", (med["name"], qty, "New stock received", self.app.user))
        messagebox.showinfo("Stock updated", f"{med['name']}: new stock is {med['quantity']}.")
        self.qty_var.set("1")
        self.refresh()

    def remove_stock(self):
        try:
            med_id, qty = self.read_inputs()
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        reason = self.reason_var.get().strip()
        if not reason:
            messagebox.showwarning("Reason needed", "Please write a reason for removing stock.")
            return
        with self.db.transaction() as cur:
            cur.execute("UPDATE medicines SET quantity = quantity - %s "
                        "WHERE id = %s AND quantity >= %s RETURNING name, quantity",
                        (qty, med_id, qty))
            med = cur.fetchone()
            if med:
                cur.execute("INSERT INTO stock_log(medicine_name, change, reason, username) "
                            "VALUES (%s, %s, %s, %s)", (med["name"], -qty, reason, self.app.user))
        if not med:
            messagebox.showwarning("Not enough stock", "That much stock is not available.")
            return
        messagebox.showinfo("Stock updated", f"{med['name']}: new stock is {med['quantity']}.")
        self.qty_var.set("1")
        self.reason_var.set("")
        self.refresh()


class BillingPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.cart = {}    # medicine_id -> {"id", "name", "price", "qty"}
        self.rows = {}
        self.header("New Bill")
        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var, foreground=C["primary_dark"],
                  font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        # ----- left: medicine list -----
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        bar = ttk.Frame(left)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Search medicine:").pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search_var, width=30).pack(side="left", padx=8)
        self.search_var.trace_add("write", lambda *_: self.load_medicines())
        frame, self.med_tree = make_table(
            left, [("name", "Medicine", 190, "w"), ("price", "Price", 80, "e"),
                   ("qty", "Stock", 60, "center"), ("expiry", "Expiry", 95, "center")], height=14)
        frame.pack(fill="both", expand=True)
        self.med_tree.bind("<Double-1>", lambda _e: self.add_to_cart())
        add_bar = ttk.Frame(left)
        add_bar.pack(fill="x", pady=(10, 0))
        ttk.Label(add_bar, text="Quantity:").pack(side="left")
        self.qty_var = tk.StringVar(value="1")
        qty_spin = ttk.Spinbox(add_bar, from_=1, to=9999, textvariable=self.qty_var, width=7)
        qty_spin.pack(side="left", padx=8)
        qty_spin.bind("<Return>", lambda _e: self.add_to_cart())
        ttk.Button(add_bar, text="Add to Cart", style="Primary.TButton",
                   command=self.add_to_cart).pack(side="left")
        ttk.Label(add_bar, text="(double-click bhi chalta hai)",
                  foreground=C["muted"]).pack(side="left", padx=10)

        # ----- right: cart -----
        right = card_frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        inner = ttk.Frame(right, style="Card.TFrame", padding=14)
        inner.pack(fill="both", expand=True)
        ttk.Label(inner, text="Cart", style="CardTitle.TLabel").pack(anchor="w")
        frame, self.cart_tree = make_table(
            inner, [("name", "Medicine", 130, "w"), ("qty", "Qty", 45, "center"),
                    ("price", "Price", 70, "e"), ("total", "Total", 80, "e")], height=7)
        frame.pack(fill="both", expand=True, pady=8)
        self.cart_tree.bind("<<TreeviewSelect>>", self.on_cart_select)
        self.cart_tree.bind("<Double-1>", lambda _e: self.qty_entry.focus_set())

        qrow = ttk.Frame(inner, style="Card.TFrame")
        qrow.pack(fill="x", pady=(0, 8))
        ttk.Label(qrow, text="Change quantity:", style="Card.TLabel").pack(side="left")
        ttk.Button(qrow, text="-", width=3, style="Neutral.TButton",
                   command=lambda: self.change_qty(-1)).pack(side="left", padx=(8, 2))
        self.cart_qty_var = tk.StringVar()
        self.qty_entry = ttk.Entry(qrow, textvariable=self.cart_qty_var, width=6, justify="center")
        self.qty_entry.pack(side="left", padx=2)
        self.qty_entry.bind("<Return>", lambda _e: self.set_qty())
        ttk.Button(qrow, text="+", width=3, style="Neutral.TButton",
                   command=lambda: self.change_qty(1)).pack(side="left", padx=2)
        ttk.Button(qrow, text="Set", style="Primary.TButton",
                   command=self.set_qty).pack(side="left", padx=(6, 0))

        row = ttk.Frame(inner, style="Card.TFrame")
        row.pack(fill="x", pady=(0, 8))
        ttk.Button(row, text="Remove Item", style="Neutral.TButton",
                   command=self.remove_selected).pack(side="left")
        ttk.Button(row, text="Clear Cart", style="Neutral.TButton",
                   command=self.clear_cart).pack(side="left", padx=6)

        tot = ttk.Frame(inner, style="Card.TFrame")
        tot.pack(fill="x")
        tot.columnconfigure(0, weight=1)
        ttk.Label(tot, text="Subtotal", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.subtotal_lbl = ttk.Label(tot, text=money(0), style="Card.TLabel")
        self.subtotal_lbl.grid(row=0, column=1, sticky="e")
        ttk.Label(tot, text="Discount (%)", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=6)
        self.discount_var = tk.StringVar(value="0")
        ttk.Entry(tot, textvariable=self.discount_var, width=10, justify="right").grid(
            row=1, column=1, sticky="e")
        self.discount_var.trace_add("write", lambda *_: self.update_totals())
        ttk.Label(tot, text="Discount amount", style="Card.TLabel").grid(row=2, column=0, sticky="w")
        self.discount_lbl = ttk.Label(tot, text=money(0), style="Card.TLabel")
        self.discount_lbl.grid(row=2, column=1, sticky="e")
        ttk.Label(tot, text="TOTAL", style="CardBig.TLabel").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.total_lbl = ttk.Label(tot, text=money(0), style="CardBig.TLabel")
        self.total_lbl.grid(row=3, column=1, sticky="e", pady=(6, 0))
        ttk.Button(inner, text="Complete Sale", style="Primary.TButton",
                   command=self.complete_sale).pack(fill="x", pady=(14, 0))

    def refresh(self):
        self.load_medicines()

    def load_medicines(self):
        rows = self.db.search_medicines(self.search_var.get())
        self.rows = {r["id"]: r for r in rows}
        fill_table(self.med_tree, [
            (str(r["id"]), (r["name"], f"{r['price']:.2f}", r["quantity"], r["expiry"]),
             medicine_status(r)[1]) for r in rows])

    # ----- cart maths -----
    def subtotal(self):
        return sum(i["price"] * i["qty"] for i in self.cart.values())

    def discount_percent(self):
        try:
            pct = float(self.discount_var.get() or 0)
        except ValueError:
            pct = 0
        return min(max(pct, 0), 100)

    def update_totals(self):
        sub = self.subtotal()
        discount = round(sub * self.discount_percent() / 100, 2)
        self.subtotal_lbl.configure(text=money(sub))
        self.discount_lbl.configure(text="- " + money(discount))
        self.total_lbl.configure(text=money(sub - discount))

    def refresh_cart(self, select=None):
        fill_table(self.cart_tree, [
            (str(i["id"]), (i["name"], i["qty"], f"{i['price']:.2f}",
                            f"{i['price'] * i['qty']:.2f}"), ())
            for i in self.cart.values()])
        self.update_totals()
        if select in self.cart:
            self.cart_tree.selection_set(str(select))
        else:
            self.cart_qty_var.set("")

    # ----- cart actions -----
    def add_to_cart(self):
        selected = self.med_tree.selection()
        if not selected:
            messagebox.showinfo("Select medicine", "Please select a medicine from the list first.")
            return
        med = self.rows[int(selected[0])]
        try:
            qty = parse_int(self.qty_var.get(), "Quantity", 1)
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        if med["expiry"] < date.today():
            messagebox.showwarning("Expired", f"{med['name']} is expired and cannot be sold.")
            return
        in_cart = self.cart[med["id"]]["qty"] if med["id"] in self.cart else 0
        available = med["quantity"] - in_cart
        if qty > available:
            messagebox.showwarning("Not enough stock", f"Only {available} left in stock.")
            return
        if med["id"] in self.cart:
            self.cart[med["id"]]["qty"] += qty
        else:
            self.cart[med["id"]] = {"id": med["id"], "name": med["name"],
                                    "price": float(med["price"]), "qty": qty}
        self.qty_var.set("1")
        self.refresh_cart(select=med["id"])

    def selected_cart_id(self):
        selected = self.cart_tree.selection()
        return int(selected[0]) if selected else None

    def on_cart_select(self, _event=None):
        medicine_id = self.selected_cart_id()
        if medicine_id in self.cart:
            self.cart_qty_var.set(str(self.cart[medicine_id]["qty"]))

    def change_qty(self, delta):
        medicine_id = self.selected_cart_id()
        if medicine_id is None:
            messagebox.showinfo("Select item", "Pehle cart mein se koi item select karein.")
            return
        self.apply_qty(medicine_id, self.cart[medicine_id]["qty"] + delta)

    def set_qty(self):
        medicine_id = self.selected_cart_id()
        if medicine_id is None:
            messagebox.showinfo("Select item", "Pehle cart mein se koi item select karein.")
            return
        try:
            qty = parse_int(self.cart_qty_var.get(), "Quantity", 1)
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        self.apply_qty(medicine_id, qty)

    def apply_qty(self, medicine_id, qty):
        if qty <= 0:                      # "-" dabane se quantity 0 ho to item hat jata hai
            self.cart.pop(medicine_id, None)
            self.refresh_cart()
            return
        med = self.db.run("SELECT quantity FROM medicines WHERE id = %s",
                          (medicine_id,), fetch="one")
        available = med["quantity"] if med else 0
        if qty > available:
            messagebox.showwarning("Not enough stock", f"Only {available} in stock.")
            self.cart_qty_var.set(str(self.cart[medicine_id]["qty"]))
            return
        self.cart[medicine_id]["qty"] = qty
        self.refresh_cart(select=medicine_id)

    def remove_selected(self):
        medicine_id = self.selected_cart_id()
        if medicine_id is not None:
            self.cart.pop(medicine_id, None)
            self.refresh_cart()

    def clear_cart(self):
        self.cart.clear()
        self.discount_var.set("0")
        self.refresh_cart()

    # ----- finish the bill -----
    def complete_sale(self):
        if not self.cart:
            messagebox.showinfo("Empty cart", "Please add at least one medicine.")
            return
        try:
            percent = parse_float(self.discount_var.get() or "0", "Discount %")
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        if percent > 100:
            messagebox.showwarning("Discount", "Discount cannot be more than 100%.")
            return
        subtotal = round(self.subtotal(), 2)
        discount = round(subtotal * percent / 100, 2)
        total = round(subtotal - discount, 2)
        if not messagebox.askyesno(
                "Confirm sale",
                f"Subtotal: {money(subtotal)}\nDiscount ({percent:g}%): {money(discount)}\n"
                f"Total: {money(total)}\n\nComplete this sale?"):
            return
        items = list(self.cart.values())
        try:
            sale_id, when = self.db.save_sale(self.app.user, items, subtotal, percent, discount, total)
        except ValueError as e:
            messagebox.showerror("Sale failed", f"{e}\nNothing was saved. Please check the cart.")
            self.load_medicines()
            return
        text = build_receipt(sale_id, self.app.user, when, items, subtotal, discount, total, percent)
        path = save_receipt(sale_id, text)
        self.clear_cart()
        self.load_medicines()
        printed = False
        if load_printer_config()["auto_print"] == "yes":
            try:
                print_thermal(text)
                printed = True
            except Exception as e:
                messagebox.showerror(
                    "Printer error",
                    f"Bill #{sale_id} save ho gaya, lekin print nahi hua:\n{e}")
        if printed:
            self.status_var.set(f"Bill #{sale_id} saved and printed.  Total: {money(total)}")
        else:
            self.status_var.set(f"Bill #{sale_id} saved.  Total: {money(total)}")
            ReceiptWindow(self, text, path)


class ReportsPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.header("Sales Reports")
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 10))
        today = date.today().isoformat()
        self.from_var, self.to_var = tk.StringVar(value=today), tk.StringVar(value=today)
        ttk.Label(bar, text="From (YYYY-MM-DD):").pack(side="left")
        ttk.Entry(bar, textvariable=self.from_var, width=12).pack(side="left", padx=(6, 14))
        ttk.Label(bar, text="To:").pack(side="left")
        ttk.Entry(bar, textvariable=self.to_var, width=12).pack(side="left", padx=(6, 14))
        ttk.Button(bar, text="Show Report", style="Primary.TButton", command=self.refresh).pack(side="left")

        self.summary = tk.StringVar()
        ttk.Label(self, textvariable=self.summary, font=("Segoe UI", 12, "bold"),
                  foreground=C["primary_dark"]).pack(anchor="w", pady=(0, 10))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(1, weight=1)
        ttk.Label(body, text="Bills (double-click to view receipt)", style="CardTitle.TLabel",
                  background=C["bg"]).grid(row=0, column=0, sticky="w", pady=(0, 6))
        ttk.Label(body, text="Top selling medicines", style="CardTitle.TLabel",
                  background=C["bg"]).grid(row=0, column=1, sticky="w", padx=(12, 0), pady=(0, 6))
        f1, self.bills_tree = make_table(
            body, [("id", "Bill", 50, "center"), ("time", "Time", 140, "w"),
                   ("cashier", "Cashier", 90, "w"), ("pct", "Disc %", 60, "center"),
                   ("discount", "Discount", 80, "e"),
                   ("total", "Total", 100, "e")], height=14)
        f1.grid(row=1, column=0, sticky="nsew")
        self.bills_tree.bind("<Double-1>", self.open_receipt)
        f2, self.items_tree = make_table(
            body, [("name", "Medicine", 150, "w"), ("qty", "Sold", 55, "center"),
                   ("amount", "Amount", 90, "e")], height=14)
        f2.grid(row=1, column=1, sticky="nsew", padx=(12, 0))

    def refresh(self):
        try:
            start = parse_date(self.from_var.get(), "From date")
            end = parse_date(self.to_var.get(), "To date")
        except ValueError as e:
            messagebox.showwarning("Check input", str(e))
            return
        bills = self.db.run(
            "SELECT id, sale_time, cashier, discount_percent, discount, total FROM sales "
            "WHERE sale_time::date BETWEEN %s AND %s ORDER BY id DESC", (start, end))
        items = self.db.run(
            "SELECT si.medicine_name, SUM(si.quantity) AS qty, SUM(si.line_total) AS amount "
            "FROM sale_items si JOIN sales s ON s.id = si.sale_id "
            "WHERE s.sale_time::date BETWEEN %s AND %s "
            "GROUP BY si.medicine_name ORDER BY qty DESC LIMIT 10", (start, end))
        total = sum(float(b["total"]) for b in bills)
        disc = sum(float(b["discount"]) for b in bills)
        self.summary.set(f"Bills: {len(bills)}      Total sales: {money(total)}      "
                         f"Discounts given: {money(disc)}")
        fill_table(self.bills_tree, [
            (str(b["id"]), (b["id"], b["sale_time"].strftime("%Y-%m-%d %H:%M"), b["cashier"],
                            f"{float(b['discount_percent']):g}%", f"{b['discount']:.2f}",
                            f"{b['total']:.2f}"), ()) for b in bills])
        fill_table(self.items_tree, [
            (None, (i["medicine_name"], i["qty"], f"{i['amount']:.2f}"), ()) for i in items])

    def open_receipt(self, _event=None):
        selected = self.bills_tree.selection()
        if not selected:
            return
        sale = self.db.run("SELECT * FROM sales WHERE id = %s", (int(selected[0]),), fetch="one")
        rows = self.db.run("SELECT * FROM sale_items WHERE sale_id = %s ORDER BY id", (sale["id"],))
        items = [{"name": r["medicine_name"], "qty": r["quantity"], "price": float(r["price"])} for r in rows]
        text = build_receipt(sale["id"], sale["cashier"], sale["sale_time"], items,
                             sale["subtotal"], sale["discount"], sale["total"],
                             sale["discount_percent"])
        ReceiptWindow(self, text)


class UsersPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.header("Staff Accounts")
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        card = card_frame(body)
        card.pack(side="left", fill="y", padx=(0, 16))
        inner = ttk.Frame(card, style="Card.TFrame", padding=16)
        inner.pack()
        ttk.Label(inner, text="Add New Account", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))
        self.user_var, self.pass_var, self.role_var = tk.StringVar(), tk.StringVar(), tk.StringVar(value="cashier")
        ttk.Label(inner, text="Username", style="Card.TLabel").pack(anchor="w")
        ttk.Entry(inner, textvariable=self.user_var, width=26).pack(fill="x", pady=(0, 8))
        ttk.Label(inner, text="Password", style="Card.TLabel").pack(anchor="w")
        ttk.Entry(inner, textvariable=self.pass_var, show="*").pack(fill="x", pady=(0, 8))
        ttk.Label(inner, text="Role", style="Card.TLabel").pack(anchor="w")
        ttk.Combobox(inner, textvariable=self.role_var, values=["cashier", "admin"],
                     state="readonly").pack(fill="x", pady=(0, 12))
        ttk.Button(inner, text="Add Account", style="Primary.TButton", command=self.add).pack(fill="x", pady=3)
        ttk.Button(inner, text="Delete Selected", style="Danger.TButton", command=self.delete).pack(fill="x", pady=3)
        frame, self.tree = make_table(
            body, [("username", "Username", 200, "w"), ("role", "Role", 100, "center")], height=14)
        frame.pack(side="left", fill="both", expand=True)

    def refresh(self):
        rows = self.db.run("SELECT username, role FROM users ORDER BY username")
        fill_table(self.tree, [(r["username"], (r["username"], r["role"]), ()) for r in rows])

    def add(self):
        username, password = self.user_var.get().strip(), self.pass_var.get()
        if not username:
            messagebox.showwarning("Check input", "Please enter a username.")
            return
        if len(password) < 4:
            messagebox.showwarning("Weak password", "Password must be at least 4 characters.")
            return
        try:
            self.db.run("INSERT INTO users VALUES (%s, %s, %s)",
                        (username, hash_password(password), self.role_var.get()), fetch=None)
        except psycopg2.IntegrityError:
            messagebox.showwarning("Duplicate", "This username already exists.")
            return
        self.user_var.set("")
        self.pass_var.set("")
        self.refresh()

    def delete(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Delete", "Please select an account first.")
            return
        username = selected[0]
        if username == self.app.user:
            messagebox.showwarning("Not allowed", "You cannot delete the account you are using.")
            return
        if messagebox.askyesno("Delete account", f"Delete account '{username}'?"):
            self.db.run("DELETE FROM users WHERE username = %s", (username,), fetch=None)
            self.refresh()


# ============================ MAIN APP ============================
def connect_database(root):
    cfg = load_db_config()
    while True:
        try:
            ensure_database(cfg)
            db = Database(cfg)
            db.init_schema()
            return db
        except (psycopg2.Error, ValueError) as error:
            dialog = DbSettingsDialog(root, cfg, str(error))
            root.wait_window(dialog)
            if not dialog.saved:
                return None
            cfg = load_db_config()


class PharmacyApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} - Pharmacy Management System")
        self.configure(bg=C["bg"])
        self.minsize(1100, 660)
        center_window(self, 1200, 720)
        setup_style(self)
        self.db = None
        self.user = None
        self.role = None
        tk.Label(self, text="Connecting to database...", bg=C["bg"], fg=C["muted"],
                 font=("Segoe UI", 14)).pack(expand=True)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(200, self.start)

    def report_callback_exception(self, exc, val, tb):
        messagebox.showerror("Error", f"Something went wrong:\n\n{val}")

    def on_close(self):
        """Band karte waqt din mein ek baar apne aap backup ban jata hai."""
        try:
            if self.db is not None and self.user is not None and not backup_exists_today():
                make_backup(self.db)
        except Exception:
            pass
        self.destroy()

    def backup_now(self):
        folder = make_backup(self.db)
        messagebox.showinfo("Backup done", f"Backup yahan save ho gaya:\n{os.path.abspath(folder)}")

    def open_printer_settings(self):
        PrinterSettingsDialog(self)

    def clear(self):
        for widget in self.winfo_children():
            widget.destroy()

    def start(self):
        self.db = connect_database(self)
        if self.db is None:
            self.destroy()
            return
        self.show_login()

    # ---------- login ----------
    def show_login(self):
        self.clear()
        self.user = self.role = None
        wrap = tk.Frame(self, bg=C["primary"])
        wrap.pack(fill="both", expand=True)
        card = tk.Frame(wrap, bg="white", padx=44, pady=36)
        card.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(card, text=APP_NAME, font=("Segoe UI", 24, "bold"), bg="white",
                 fg=C["primary_dark"]).pack()
        tk.Label(card, text="Pharmacy Management System", bg="white",
                 fg=C["muted"]).pack(pady=(0, 22))
        user_var, pass_var = tk.StringVar(), tk.StringVar()
        tk.Label(card, text="Username", bg="white", anchor="w").pack(fill="x")
        user_entry = ttk.Entry(card, textvariable=user_var, width=32)
        user_entry.pack(pady=(0, 10))
        tk.Label(card, text="Password", bg="white", anchor="w").pack(fill="x")
        pass_entry = ttk.Entry(card, textvariable=pass_var, show="*", width=32)
        pass_entry.pack(pady=(0, 18))

        def attempt(_event=None):
            row = self.db.run("SELECT * FROM users WHERE username = %s",
                              (user_var.get().strip(),), fetch="one")
            if row and check_password(pass_var.get(), row["password_hash"]):
                self.user, self.role = row["username"], row["role"]
                self.build_main()
            else:
                messagebox.showerror("Login failed", "Wrong username or password.")
                pass_var.set("")

        ttk.Button(card, text="Login", style="Primary.TButton", command=attempt).pack(fill="x")
        user_entry.bind("<Return>", attempt)
        pass_entry.bind("<Return>", attempt)
        user_entry.focus()

    # ---------- main layout ----------
    def build_main(self):
        self.clear()
        side = tk.Frame(self, bg=C["side"], width=230)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Label(side, text=APP_NAME, bg=C["side"], fg="white",
                 font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=20, pady=(24, 2))
        tk.Label(side, text=f"{self.user} ({self.role})", bg=C["side"],
                 fg=C["side_text"]).pack(anchor="w", padx=20, pady=(0, 24))

        content = ttk.Frame(self)
        content.pack(side="right", fill="both", expand=True)

        nav = [("Dashboard", DashboardPage, True), ("Billing", BillingPage, False),
               ("Medicines", MedicinesPage, False), ("Stock", StockPage, True),
               ("Reports", ReportsPage, True), ("Users", UsersPage, True)]
        self.pages, self.nav_buttons = {}, {}
        for label, page_class, admin_only in nav:
            if admin_only and self.role != "admin":
                continue
            page = page_class(content, self)
            page.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.pages[label] = page
            button = tk.Button(side, text=f"   {label}", anchor="w", bg=C["side"], fg="white",
                               activebackground=C["side_hover"], activeforeground="white",
                               relief="flat", bd=0, font=("Segoe UI", 11), padx=10, pady=10,
                               cursor="hand2", command=lambda n=label: self.show_page(n))
            button.pack(fill="x", padx=10, pady=2)
            self.nav_buttons[label] = button

        bottom = tk.Frame(side, bg=C["side"])
        bottom.pack(side="bottom", fill="x", pady=16)
        extras = [("Change Password", lambda: ChangePasswordDialog(self, self.db, self.user)),
                  ("Logout", self.show_login)]
        if self.role == "admin":
            extras = [("Printer Settings", self.open_printer_settings),
                      ("Backup Now", self.backup_now)] + extras
        for text, cmd in extras:
            tk.Button(bottom, text=f"   {text}", anchor="w", bg=C["side"], fg=C["side_text"],
                      activebackground=C["side_hover"], activeforeground="white", relief="flat",
                      bd=0, font=("Segoe UI", 10), padx=10, pady=8, cursor="hand2",
                      command=cmd).pack(fill="x", padx=10)

        self.show_page("Dashboard" if self.role == "admin" else "Billing")

    def show_page(self, name):
        for label, button in self.nav_buttons.items():
            button.configure(bg=C["side_hover"] if label == name else C["side"])
        page = self.pages[name]
        page.refresh()
        page.tkraise()


if __name__ == "__main__":
    PharmacyApp().mainloop()