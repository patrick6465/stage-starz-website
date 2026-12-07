from __future__ import annotations

import sqlite3
from typing import Any, Iterable

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

from config import DATABASE_URL, SQLITE_DB_PATH, USE_POSTGRES


class DatabaseConnection:
    """Small compatibility layer for PostgreSQL and SQLite."""

    def __init__(self):
        if USE_POSTGRES:
            if psycopg is None:
                raise RuntimeError(
                    "DATABASE_URL is configured but psycopg is not installed."
                )
            self.backend = "postgresql"
            self.connection = psycopg.connect(
                DATABASE_URL,
                row_factory=dict_row,
                autocommit=False,
                connect_timeout=5,
            )
        else:
            self.backend = "sqlite"
            self.connection = sqlite3.connect(SQLITE_DB_PATH)
            self.connection.row_factory = sqlite3.Row

    def _sql(self, statement: str) -> str:
        if self.backend == "postgresql":
            return statement.replace("?", "%s")
        return statement

    def execute(self, statement: str, parameters: Iterable[Any] = ()):
        return self.connection.execute(self._sql(statement), tuple(parameters))

    def executemany(self, statement: str, parameter_rows):
        if self.backend == "postgresql":
            with self.connection.cursor() as cursor:
                return cursor.executemany(self._sql(statement), parameter_rows)
        return self.connection.executemany(self._sql(statement), parameter_rows)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()


def get_db() -> DatabaseConnection:
    return DatabaseConnection()




def init_db() -> None:
    connection = get_db()
    cursor = connection

    if connection.backend == "postgresql":
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price DOUBLE PRECISION NOT NULL DEFAULT 0,
                sale_price DOUBLE PRECISION,
                fulfillment_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
                stock INTEGER NOT NULL DEFAULT 0,
                sizes TEXT NOT NULL DEFAULT 'One Size',
                colors TEXT NOT NULL DEFAULT 'Default',
                show_color INTEGER NOT NULL DEFAULT 1,
                allow_name INTEGER NOT NULL DEFAULT 0,
                require_name INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                image_url TEXT NOT NULL DEFAULT '',
                emoji TEXT NOT NULL DEFAULT '⭐'
            )
            """
        )
        cursor.execute(
            "ALTER TABLE products ADD COLUMN IF NOT EXISTS show_color INTEGER NOT NULL DEFAULT 1"
        )
        cursor.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS require_name INTEGER NOT NULL DEFAULT 0")
    else:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price REAL NOT NULL DEFAULT 0,
                sale_price REAL,
                fulfillment_fee REAL NOT NULL DEFAULT 0,
                stock INTEGER NOT NULL DEFAULT 0,
                sizes TEXT NOT NULL DEFAULT 'One Size',
                colors TEXT NOT NULL DEFAULT 'Default',
                show_color INTEGER NOT NULL DEFAULT 1,
                allow_name INTEGER NOT NULL DEFAULT 0,
                require_name INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                image_url TEXT NOT NULL DEFAULT '',
                emoji TEXT NOT NULL DEFAULT '⭐'
            )
            """
        )
        columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(products)").fetchall()
        }
        if "show_color" not in columns:
            cursor.execute(
                "ALTER TABLE products ADD COLUMN show_color INTEGER NOT NULL DEFAULT 1"
            )
        if "require_name" not in columns:
            cursor.execute("ALTER TABLE products ADD COLUMN require_name INTEGER NOT NULL DEFAULT 0")

    id_column = "SERIAL PRIMARY KEY" if connection.backend == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS activity_log (
            id {id_column},
            action TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS homepage_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS announcements (
            id {id_column},
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            button_text TEXT NOT NULL DEFAULT '',
            button_link TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            priority INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {id_column},
            order_number TEXT NOT NULL UNIQUE,
            customer_name TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_phone TEXT NOT NULL DEFAULT '',
            payment_method TEXT NOT NULL,
            fulfillment_method TEXT NOT NULL DEFAULT 'Studio Pickup',
            notes TEXT NOT NULL DEFAULT '',
            subtotal DOUBLE PRECISION NOT NULL DEFAULT 0,
            name_fees DOUBLE PRECISION NOT NULL DEFAULT 0,
            fulfillment_fees DOUBLE PRECISION NOT NULL DEFAULT 0,
            shipping_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
            tax DOUBLE PRECISION NOT NULL DEFAULT 0,
            total DOUBLE PRECISION NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'New',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # Existing production databases may predate shipping_fee. CREATE TABLE
    # IF NOT EXISTS alone does not upgrade their order schema.
    if connection.backend == "postgresql":
        cursor.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_fee DOUBLE PRECISION NOT NULL DEFAULT 0")
    else:
        order_columns = {row["name"] for row in cursor.execute("PRAGMA table_info(orders)").fetchall()}
        if "shipping_fee" not in order_columns:
            cursor.execute("ALTER TABLE orders ADD COLUMN shipping_fee REAL NOT NULL DEFAULT 0")

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS order_items (
            id {id_column},
            order_id INTEGER NOT NULL,
            product_id INTEGER,
            product_name TEXT NOT NULL,
            size TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '',
            requested_name TEXT NOT NULL DEFAULT '',
            item_price DOUBLE PRECISION NOT NULL DEFAULT 0,
            name_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
            fulfillment_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
            quantity INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute("""CREATE TABLE IF NOT EXISTS store_studio_order_requests (
        request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, order_number TEXT NOT NULL)""")

    # Legacy production stores use unit_price, while newer reports read item_price.
    # Add the compatibility column only once and preserve existing item values.
    if connection.backend == "postgresql":
        item_columns = {row["column_name"] for row in cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='order_items'"
        ).fetchall()}
    else:
        item_columns = {row["name"] for row in cursor.execute("PRAGMA table_info(order_items)").fetchall()}
    if "item_price" not in item_columns:
        cursor.execute("ALTER TABLE order_items ADD COLUMN item_price DOUBLE PRECISION NOT NULL DEFAULT 0")
        if "unit_price" in item_columns:
            cursor.execute("UPDATE order_items SET item_price=COALESCE(unit_price,0)")

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS customers (
            id {id_column},
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Active',
            tags TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            order_count INTEGER NOT NULL DEFAULT 0,
            lifetime_value DOUBLE PRECISION NOT NULL DEFAULT 0,
            last_order_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS customer_notes (
            id {id_column},
            customer_id INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(customer_id) REFERENCES customers(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS families (
            id {id_column},
            family_name TEXT NOT NULL,
            primary_email TEXT NOT NULL DEFAULT '',
            primary_phone TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            customer_count INTEGER NOT NULL DEFAULT 0,
            order_count INTEGER NOT NULL DEFAULT 0,
            lifetime_value DOUBLE PRECISION NOT NULL DEFAULT 0,
            last_activity_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS family_notes (
            id {id_column},
            family_id INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            id {id_column},
            migration_key TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'applied',
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            execution_ms INTEGER NOT NULL DEFAULT 0,
            details TEXT NOT NULL DEFAULT ''
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS students (
            id {id_column},
            family_id INTEGER,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            preferred_name TEXT NOT NULL DEFAULT '',
            birth_date TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Active',
            competition_team INTEGER NOT NULL DEFAULT 0,
            photo_url TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            school TEXT NOT NULL DEFAULT '',
            grade TEXT NOT NULL DEFAULT '',
            leotard_size TEXT NOT NULL DEFAULT '',
            costume_size TEXT NOT NULL DEFAULT '',
            shoe_size TEXT NOT NULL DEFAULT '',
            warmup_size TEXT NOT NULL DEFAULT '',
            medical_notes TEXT NOT NULL DEFAULT '',
            general_notes TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS student_notes (
            id {id_column},
            student_id INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS admin_users (
            id {id_column},
            username TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'office_staff',
            active INTEGER NOT NULL DEFAULT 1,
            last_login_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS admin_login_history (
            id {id_column},
            admin_user_id INTEGER,
            username TEXT NOT NULL,
            success INTEGER NOT NULL DEFAULT 0,
            ip_address TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(admin_user_id) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS file_center_folders (
            id {id_column},
            name TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'family',
            owner_user_id INTEGER,
            parent_id INTEGER,
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(owner_user_id) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(parent_id) REFERENCES file_center_folders(id) ON DELETE CASCADE,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS file_center_files (
            id {id_column},
            object_key TEXT NOT NULL UNIQUE,
            original_name TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
            size_bytes BIGINT NOT NULL DEFAULT 0,
            uploaded_by INTEGER,
            visibility TEXT NOT NULL DEFAULT 'family',
            folder_id INTEGER,
            content_fingerprint TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(uploaded_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(folder_id) REFERENCES file_center_folders(id) ON DELETE SET NULL
        )
        """
    )
    if connection.backend == "postgresql":
        cursor.execute(
            "ALTER TABLE file_center_files ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'family'"
        )
        cursor.execute(
            "ALTER TABLE file_center_files ADD COLUMN IF NOT EXISTS folder_id INTEGER"
        )
        cursor.execute(
            "ALTER TABLE file_center_files ADD COLUMN IF NOT EXISTS content_fingerprint TEXT NOT NULL DEFAULT ''"
        )
    else:
        file_center_columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(file_center_files)").fetchall()
        }
        if "visibility" not in file_center_columns:
            cursor.execute(
                "ALTER TABLE file_center_files ADD COLUMN visibility TEXT NOT NULL DEFAULT 'family'"
            )
        if "folder_id" not in file_center_columns:
            cursor.execute(
                "ALTER TABLE file_center_files ADD COLUMN folder_id INTEGER"
            )
        if "content_fingerprint" not in file_center_columns:
            cursor.execute(
                "ALTER TABLE file_center_files ADD COLUMN content_fingerprint TEXT NOT NULL DEFAULT ''"
            )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS teachers (
            id {id_column},
            admin_user_id INTEGER,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            bio TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(admin_user_id) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS classes (
            id {id_column},
            name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '',
            level TEXT NOT NULL DEFAULT '',
            teacher_id INTEGER,
            room TEXT NOT NULL DEFAULT '',
            day_of_week TEXT NOT NULL DEFAULT '',
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            capacity INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            season TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(teacher_id) REFERENCES teachers(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS class_enrollments (
            id {id_column},
            class_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Active',
            enrolled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            notes TEXT NOT NULL DEFAULT '',
            UNIQUE(class_id, student_id),
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS class_sessions (
            id {id_column},
            class_id INTEGER NOT NULL,
            session_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Scheduled',
            topic TEXT NOT NULL DEFAULT '',
            teacher_notes TEXT NOT NULL DEFAULT '',
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(class_id, session_date),
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS attendance_records (
            id {id_column},
            session_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Unmarked',
            minutes_late INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            marked_by INTEGER,
            marked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(session_id, student_id),
            FOREIGN KEY(session_id) REFERENCES class_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY(marked_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS billing_charges (
            id {id_column},
            family_id INTEGER NOT NULL,
            student_id INTEGER,
            charge_type TEXT NOT NULL DEFAULT 'Tuition',
            description TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            due_date TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Open',
            reference TEXT NOT NULL DEFAULT '',
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            voided_at TIMESTAMP,
            voided_by INTEGER,
            void_reason TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE SET NULL,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(voided_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS billing_payments (
            id {id_column},
            family_id INTEGER NOT NULL,
            amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT 'Cash',
            payment_date TEXT NOT NULL,
            reference TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Posted',
            received_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            voided_at TIMESTAMP,
            voided_by INTEGER,
            void_reason TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE,
            FOREIGN KEY(received_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(voided_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS workflow_events (
            id {id_column},
            event_type TEXT NOT NULL,
            source_module TEXT NOT NULL DEFAULT '',
            source_id TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            severity TEXT NOT NULL DEFAULT 'info',
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS workflow_rules (
            id {id_column},
            name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            action_type TEXT NOT NULL DEFAULT 'dashboard_notification',
            title_template TEXT NOT NULL,
            message_template TEXT NOT NULL DEFAULT '',
            severity TEXT NOT NULL DEFAULT 'info',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS workflow_tasks (
            id {id_column},
            rule_id INTEGER,
            event_id INTEGER,
            task_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            title TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '',
            scheduled_for TIMESTAMP,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMP,
            FOREIGN KEY(rule_id) REFERENCES workflow_rules(id) ON DELETE SET NULL,
            FOREIGN KEY(event_id) REFERENCES workflow_events(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS notifications (
            id {id_column},
            admin_user_id INTEGER,
            title TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            severity TEXT NOT NULL DEFAULT 'info',
            source_module TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            read_at TIMESTAMP,
            dismissed_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(admin_user_id) REFERENCES admin_users(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS recital_productions (
            id {id_column},
            name TEXT NOT NULL,
            season TEXT NOT NULL DEFAULT '',
            venue TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Planning',
            description TEXT NOT NULL DEFAULT '',
            ticket_status TEXT NOT NULL DEFAULT 'Not On Sale',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS recital_shows (
            id {id_column},
            production_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            show_date TEXT NOT NULL DEFAULT '',
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            doors_open_time TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Scheduled',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(production_id) REFERENCES recital_productions(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS recital_performances (
            id {id_column},
            show_id INTEGER NOT NULL,
            class_id INTEGER,
            title TEXT NOT NULL,
            performance_order INTEGER NOT NULL DEFAULT 0,
            performance_type TEXT NOT NULL DEFAULT 'Dance',
            duration_seconds INTEGER NOT NULL DEFAULT 0,
            music_title TEXT NOT NULL DEFAULT '',
            music_url TEXT NOT NULL DEFAULT '',
            music_status TEXT NOT NULL DEFAULT 'Missing',
            entrance_notes TEXT NOT NULL DEFAULT '',
            exit_notes TEXT NOT NULL DEFAULT '',
            costume_notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Planning',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS recital_rehearsals (
            id {id_column},
            production_id INTEGER NOT NULL,
            show_id INTEGER,
            title TEXT NOT NULL,
            rehearsal_date TEXT NOT NULL DEFAULT '',
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Scheduled',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(production_id) REFERENCES recital_productions(id) ON DELETE CASCADE,
            FOREIGN KEY(show_id) REFERENCES recital_shows(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS costume_vendors (
            id {id_column}, name TEXT NOT NULL, website TEXT NOT NULL DEFAULT '',
            contact_name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS costumes (
            id {id_column}, vendor_id INTEGER, name TEXT NOT NULL,
            style_number TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '',
            season TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
            unit_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
            charge_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            order_status TEXT NOT NULL DEFAULT 'Planned',
            tracking_number TEXT NOT NULL DEFAULT '', expected_date TEXT NOT NULL DEFAULT '',
            received_date TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(vendor_id) REFERENCES costume_vendors(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS costume_class_assignments (
            id {id_column}, costume_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
            recital_performance_id INTEGER, notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(costume_id,class_id),
            FOREIGN KEY(costume_id) REFERENCES costumes(id) ON DELETE CASCADE,
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
            FOREIGN KEY(recital_performance_id) REFERENCES recital_performances(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS student_costume_assignments (
            id {id_column}, costume_id INTEGER NOT NULL, class_id INTEGER,
            student_id INTEGER NOT NULL, family_id INTEGER,
            costume_size TEXT NOT NULL DEFAULT '', tights_size TEXT NOT NULL DEFAULT '',
            shoe_size TEXT NOT NULL DEFAULT '', accessories TEXT NOT NULL DEFAULT '',
            assignment_status TEXT NOT NULL DEFAULT 'Assigned',
            alteration_status TEXT NOT NULL DEFAULT 'Not Needed',
            pickup_status TEXT NOT NULL DEFAULT 'Not Ready',
            billing_charge_id INTEGER, notes TEXT NOT NULL DEFAULT '',
            assigned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(costume_id,student_id),
            FOREIGN KEY(costume_id) REFERENCES costumes(id) ON DELETE CASCADE,
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE SET NULL,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
            FOREIGN KEY(billing_charge_id) REFERENCES billing_charges(id) ON DELETE SET NULL
        )
        """
    )


    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS competitions (
            id {id_column},
            name TEXT NOT NULL,
            venue TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            registration_deadline TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Planning',
            website TEXT NOT NULL DEFAULT '',
            hotel_name TEXT NOT NULL DEFAULT '',
            hotel_deadline TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS competition_routines (
            id {id_column},
            competition_id INTEGER NOT NULL,
            class_id INTEGER,
            recital_performance_id INTEGER,
            costume_id INTEGER,
            title TEXT NOT NULL,
            division TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            level TEXT NOT NULL DEFAULT '',
            age_group TEXT NOT NULL DEFAULT '',
            music_title TEXT NOT NULL DEFAULT '',
            music_status TEXT NOT NULL DEFAULT 'Missing',
            entry_status TEXT NOT NULL DEFAULT 'Planning',
            performance_date TEXT NOT NULL DEFAULT '',
            performance_time TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            entry_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
            FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE SET NULL,
            FOREIGN KEY(recital_performance_id) REFERENCES recital_performances(id) ON DELETE SET NULL,
            FOREIGN KEY(costume_id) REFERENCES costumes(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS competition_dancers (
            id {id_column},
            routine_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            family_id INTEGER,
            fee_charge_id INTEGER,
            registration_status TEXT NOT NULL DEFAULT 'Assigned',
            waiver_status TEXT NOT NULL DEFAULT 'Missing',
            travel_status TEXT NOT NULL DEFAULT 'Unknown',
            costume_ready INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(routine_id, student_id),
            FOREIGN KEY(routine_id) REFERENCES competition_routines(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
            FOREIGN KEY(fee_charge_id) REFERENCES billing_charges(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS competition_awards (
            id {id_column},
            routine_id INTEGER NOT NULL,
            award_name TEXT NOT NULL,
            placement TEXT NOT NULL DEFAULT '',
            score DOUBLE PRECISION NOT NULL DEFAULT 0,
            judge_notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(routine_id) REFERENCES competition_routines(id) ON DELETE CASCADE
        )
        """
    )


    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_venues (
            id {id_column},
            name TEXT NOT NULL,
            address TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_sections (
            id {id_column},
            venue_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_seats (
            id {id_column},
            section_id INTEGER NOT NULL,
            row_label TEXT NOT NULL,
            seat_number INTEGER NOT NULL,
            seat_label TEXT NOT NULL,
            seat_type TEXT NOT NULL DEFAULT 'Standard',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(section_id, row_label, seat_number),
            FOREIGN KEY(section_id) REFERENCES ticket_sections(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_show_settings (
            id {id_column},
            recital_show_id INTEGER NOT NULL UNIQUE,
            venue_id INTEGER NOT NULL,
            default_price DOUBLE PRECISION NOT NULL DEFAULT 0,
            sales_status TEXT NOT NULL DEFAULT 'Not On Sale',
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE RESTRICT
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_orders (
            id {id_column},
            recital_show_id INTEGER NOT NULL,
            family_id INTEGER,
            purchaser_name TEXT NOT NULL,
            purchaser_email TEXT NOT NULL DEFAULT '',
            purchaser_phone TEXT NOT NULL DEFAULT '',
            order_status TEXT NOT NULL DEFAULT 'Confirmed',
            payment_status TEXT NOT NULL DEFAULT 'Due',
            total_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            billing_charge_id INTEGER,
            notes TEXT NOT NULL DEFAULT '',
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            voided_at TIMESTAMP,
            voided_by INTEGER,
            void_reason TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
            FOREIGN KEY(billing_charge_id) REFERENCES billing_charges(id) ON DELETE SET NULL,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(voided_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS tickets (
            id {id_column},
            order_id INTEGER NOT NULL,
            recital_show_id INTEGER NOT NULL,
            seat_id INTEGER NOT NULL,
            ticket_code TEXT NOT NULL UNIQUE,
            price DOUBLE PRECISION NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Valid',
            checked_in_at TIMESTAMP,
            checked_in_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(recital_show_id, seat_id),
            FOREIGN KEY(order_id) REFERENCES ticket_orders(id) ON DELETE CASCADE,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(seat_id) REFERENCES ticket_seats(id) ON DELETE RESTRICT,
            FOREIGN KEY(checked_in_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_holds (
            id {id_column},
            recital_show_id INTEGER NOT NULL,
            family_id INTEGER,
            held_for_name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            expires_at TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'Active',
            created_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            released_at TIMESTAMP,
            released_by INTEGER,
            release_reason TEXT NOT NULL DEFAULT '',
            converted_order_id INTEGER,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
            FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(released_by) REFERENCES admin_users(id) ON DELETE SET NULL,
            FOREIGN KEY(converted_order_id) REFERENCES ticket_orders(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_hold_seats (
            id {id_column},
            hold_id INTEGER NOT NULL,
            recital_show_id INTEGER NOT NULL,
            seat_id INTEGER NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(recital_show_id, seat_id),
            FOREIGN KEY(hold_id) REFERENCES ticket_holds(id) ON DELETE CASCADE,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(seat_id) REFERENCES ticket_seats(id) ON DELETE RESTRICT
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_row_layouts (
            id {id_column},
            section_id INTEGER NOT NULL,
            row_label TEXT NOT NULL,
            extra_space_after INTEGER NOT NULL DEFAULT 0,
            seat_direction TEXT NOT NULL DEFAULT 'Low Left',
            notes TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(section_id, row_label),
            FOREIGN KEY(section_id) REFERENCES ticket_sections(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_venue_layouts (
            id {id_column}, venue_id INTEGER NOT NULL UNIQUE,
            booth_enabled INTEGER NOT NULL DEFAULT 0,
            booth_label TEXT NOT NULL DEFAULT 'CREW BOOTH',
            booth_position TEXT NOT NULL DEFAULT 'Rear Center',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_section_layouts (
            id {id_column}, section_id INTEGER NOT NULL UNIQUE,
            orientation TEXT NOT NULL DEFAULT 'Horizontal',
            placement TEXT NOT NULL DEFAULT 'Center',
            x_pos INTEGER NOT NULL DEFAULT 400,
            y_pos INTEGER NOT NULL DEFAULT 250,
            width_px INTEGER NOT NULL DEFAULT 600,
            height_px INTEGER NOT NULL DEFAULT 220,
            rotation_deg INTEGER NOT NULL DEFAULT 0,
            z_index INTEGER NOT NULL DEFAULT 10,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(section_id) REFERENCES ticket_sections(id) ON DELETE CASCADE
        )
        """
    )


    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_venue_objects (
            id {id_column},
            venue_id INTEGER NOT NULL,
            object_type TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            placement TEXT NOT NULL DEFAULT 'Rear Center',
            sort_order INTEGER NOT NULL DEFAULT 0,
            x_pos INTEGER NOT NULL DEFAULT 500,
            y_pos INTEGER NOT NULL DEFAULT 800,
            width_px INTEGER NOT NULL DEFAULT 180,
            height_px INTEGER NOT NULL DEFAULT 90,
            rotation_deg INTEGER NOT NULL DEFAULT 0,
            z_index INTEGER NOT NULL DEFAULT 20,
            shape TEXT NOT NULL DEFAULT 'Rectangle',
            width_units INTEGER NOT NULL DEFAULT 2,
            height_units INTEGER NOT NULL DEFAULT 1,
            notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_venue_presets (
            id {id_column},
            venue_id INTEGER NOT NULL,
            preset_key TEXT NOT NULL,
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            applied_by INTEGER,
            UNIQUE(venue_id, preset_key),
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE CASCADE,
            FOREIGN KEY(applied_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS ticket_canvas_settings (
            id {id_column},
            venue_id INTEGER NOT NULL UNIQUE,
            canvas_width INTEGER NOT NULL DEFAULT 1400,
            canvas_height INTEGER NOT NULL DEFAULT 1100,
            background_label TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(venue_id) REFERENCES ticket_venues(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS public_ticket_settings (
            id {id_column}, recital_show_id INTEGER NOT NULL UNIQUE,
            public_slug TEXT NOT NULL UNIQUE, public_enabled INTEGER NOT NULL DEFAULT 0,
            sales_open_at TIMESTAMP, sales_close_at TIMESTAMP,
            max_tickets_per_order INTEGER NOT NULL DEFAULT 12,
            hold_minutes INTEGER NOT NULL DEFAULT 10,
            allow_pay_at_studio INTEGER NOT NULL DEFAULT 1,
            allow_family_billing INTEGER NOT NULL DEFAULT 1,
            public_title TEXT NOT NULL DEFAULT '', public_description TEXT NOT NULL DEFAULT '',
            accessibility_notes TEXT NOT NULL DEFAULT '', terms_text TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE
        )
    """)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS ticket_checkout_sessions (
            id {id_column}, checkout_token TEXT NOT NULL UNIQUE,
            recital_show_id INTEGER NOT NULL, family_id INTEGER,
            purchaser_name TEXT NOT NULL DEFAULT '', purchaser_email TEXT NOT NULL DEFAULT '',
            purchaser_phone TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'Active',
            expires_at TIMESTAMP NOT NULL, converted_order_id INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
            FOREIGN KEY(converted_order_id) REFERENCES ticket_orders(id) ON DELETE SET NULL
        )
    """)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS ticket_checkout_seats (
            id {id_column}, checkout_session_id INTEGER NOT NULL,
            recital_show_id INTEGER NOT NULL, seat_id INTEGER NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(recital_show_id,seat_id),
            FOREIGN KEY(checkout_session_id) REFERENCES ticket_checkout_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(seat_id) REFERENCES ticket_seats(id) ON DELETE RESTRICT
        )
    """)

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS production_show_state (
            id {id_column}, show_id INTEGER NOT NULL UNIQUE, current_performance_id INTEGER,
            live_status TEXT NOT NULL DEFAULT 'Not Started', started_at TIMESTAMP,
            intermission_active INTEGER NOT NULL DEFAULT 0, delay_minutes INTEGER NOT NULL DEFAULT 0,
            emergency_note TEXT NOT NULL DEFAULT '', updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(current_performance_id) REFERENCES recital_performances(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS production_performance_students (
            id {id_column}, performance_id INTEGER NOT NULL, student_id INTEGER NOT NULL,
            assignment_source TEXT NOT NULL DEFAULT 'Class', quick_change INTEGER NOT NULL DEFAULT 0,
            dressing_room TEXT NOT NULL DEFAULT '', backstage_note TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(performance_id,student_id),
            FOREIGN KEY(performance_id) REFERENCES recital_performances(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS production_performance_cues (
            id {id_column}, performance_id INTEGER NOT NULL UNIQUE, lights_cue TEXT NOT NULL DEFAULT '',
            music_cue TEXT NOT NULL DEFAULT '', curtain_cue TEXT NOT NULL DEFAULT '', props_cue TEXT NOT NULL DEFAULT '',
            stage_note TEXT NOT NULL DEFAULT '', photo_allowed INTEGER NOT NULL DEFAULT 1, video_allowed INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(performance_id) REFERENCES recital_performances(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS production_assignments (
            id {id_column}, show_id INTEGER NOT NULL, performance_id INTEGER, assignment_type TEXT NOT NULL,
            person_name TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'Assigned',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(performance_id) REFERENCES recital_performances(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS production_checklist_items (
            id {id_column}, show_id INTEGER NOT NULL, category TEXT NOT NULL DEFAULT 'General', item_text TEXT NOT NULL,
            completed INTEGER NOT NULL DEFAULT 0, completed_at TIMESTAMP, completed_by INTEGER, notes TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
            FOREIGN KEY(completed_by) REFERENCES admin_users(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ticket_delivery_settings (
                id {id_column},
                recital_show_id INTEGER NOT NULL UNIQUE,
                mobile_tickets_enabled INTEGER NOT NULL DEFAULT 1,
                checkin_enabled INTEGER NOT NULL DEFAULT 1,
                allow_reentry INTEGER NOT NULL DEFAULT 0,
                reentry_limit INTEGER NOT NULL DEFAULT 1,
                door_notes TEXT NOT NULL DEFAULT '',
                delivery_message TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS ticket_checkin_events (
                id {id_column},
                ticket_id INTEGER NOT NULL,
                recital_show_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT 'Manual',
                staff_user_id INTEGER,
                notes TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(ticket_id) REFERENCES tickets(id) ON DELETE CASCADE,
                FOREIGN KEY(recital_show_id) REFERENCES recital_shows(id) ON DELETE CASCADE,
                FOREIGN KEY(staff_user_id) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS notification_templates (
                id {id_column},
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'General',
                subject TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_by INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS notification_campaigns (
                id {id_column},
                name TEXT NOT NULL,
                template_id INTEGER,
                category TEXT NOT NULL DEFAULT 'General',
                subject TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL DEFAULT '',
                recipient_scope TEXT NOT NULL DEFAULT 'Manual',
                scheduled_for TIMESTAMP,
                status TEXT NOT NULL DEFAULT 'Draft',
                created_by INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(template_id) REFERENCES notification_templates(id) ON DELETE SET NULL,
                FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS notification_recipients (
                id {id_column},
                campaign_id INTEGER NOT NULL,
                family_id INTEGER,
                student_id INTEGER,
                recipient_name TEXT NOT NULL DEFAULT '',
                recipient_email TEXT NOT NULL DEFAULT '',
                recipient_phone TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'Manual',
                source_reference TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Queued',
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(campaign_id) REFERENCES notification_campaigns(id) ON DELETE CASCADE,
                FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE SET NULL,
                FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS notification_delivery_log (
                id {id_column},
                campaign_id INTEGER NOT NULL,
                recipient_id INTEGER NOT NULL,
                channel TEXT NOT NULL DEFAULT 'Email',
                provider TEXT NOT NULL DEFAULT 'Internal Queue',
                provider_message_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Queued',
                error_message TEXT NOT NULL DEFAULT '',
                sent_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(campaign_id) REFERENCES notification_campaigns(id) ON DELETE CASCADE,
                FOREIGN KEY(recipient_id) REFERENCES notification_recipients(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS parent_portal_accounts (
                id {id_column},
                family_id INTEGER NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                last_login_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS parent_portal_activity (
                id {id_column},
                account_id INTEGER,
                family_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(account_id) REFERENCES parent_portal_accounts(id) ON DELETE SET NULL,
                FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS parent_portal_message_reads (
                id {id_column},
                account_id INTEGER NOT NULL,
                campaign_id INTEGER NOT NULL,
                read_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(account_id,campaign_id),
                FOREIGN KEY(account_id) REFERENCES parent_portal_accounts(id) ON DELETE CASCADE,
                FOREIGN KEY(campaign_id) REFERENCES notification_campaigns(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS parent_portal_documents (
                id {id_column},
                family_id INTEGER,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'General',
                description TEXT NOT NULL DEFAULT '',
                document_url TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_by INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE,
                FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS staff_portal_accounts (
                id {id_column},
                teacher_id INTEGER NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                last_login_at TIMESTAMP,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(teacher_id) REFERENCES teachers(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS staff_portal_activity (
                id {id_column},
                account_id INTEGER,
                teacher_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(account_id) REFERENCES staff_portal_accounts(id) ON DELETE SET NULL,
                FOREIGN KEY(teacher_id) REFERENCES teachers(id) ON DELETE CASCADE
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS staff_student_notes (
                id {id_column},
                teacher_id INTEGER NOT NULL,
                student_id INTEGER NOT NULL,
                class_id INTEGER,
                note TEXT NOT NULL,
                visibility TEXT NOT NULL DEFAULT 'Staff',
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(teacher_id) REFERENCES teachers(id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS staff_portal_announcements (
                id {id_column},
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                audience TEXT NOT NULL DEFAULT 'All Staff',
                active INTEGER NOT NULL DEFAULT 1,
                starts_at TIMESTAMP,
                expires_at TIMESTAMP,
                created_by INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS staff_portal_documents (
                id {id_column},
                teacher_id INTEGER,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'General',
                description TEXT NOT NULL DEFAULT '',
                document_url TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_by INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(teacher_id) REFERENCES teachers(id) ON DELETE CASCADE,
                FOREIGN KEY(created_by) REFERENCES admin_users(id) ON DELETE SET NULL
            )
            """
        )

    # Upgrade older customer tables created by earlier CRM versions.
    if connection.backend == "postgresql":
        for column_name, column_definition in [
            ("x_pos", "INTEGER NOT NULL DEFAULT 400"),
            ("y_pos", "INTEGER NOT NULL DEFAULT 250"),
            ("width_px", "INTEGER NOT NULL DEFAULT 600"),
            ("height_px", "INTEGER NOT NULL DEFAULT 220"),
            ("rotation_deg", "INTEGER NOT NULL DEFAULT 0"),
            ("z_index", "INTEGER NOT NULL DEFAULT 10"),
        ]:
            cursor.execute(f"ALTER TABLE ticket_section_layouts ADD COLUMN IF NOT EXISTS {column_name} {column_definition}")
        for column_name, column_definition in [
            ("x_pos", "INTEGER NOT NULL DEFAULT 500"),
            ("y_pos", "INTEGER NOT NULL DEFAULT 800"),
            ("width_px", "INTEGER NOT NULL DEFAULT 180"),
            ("height_px", "INTEGER NOT NULL DEFAULT 90"),
            ("rotation_deg", "INTEGER NOT NULL DEFAULT 0"),
            ("z_index", "INTEGER NOT NULL DEFAULT 20"),
            ("shape", "TEXT NOT NULL DEFAULT 'Rectangle'"),
        ]:
            cursor.execute(f"ALTER TABLE ticket_venue_objects ADD COLUMN IF NOT EXISTS {column_name} {column_definition}")

        costume_tables = {
            "costume_vendors": [("name","TEXT NOT NULL DEFAULT ''"),("website","TEXT NOT NULL DEFAULT ''"),("contact_name","TEXT NOT NULL DEFAULT ''"),("email","TEXT NOT NULL DEFAULT ''"),("phone","TEXT NOT NULL DEFAULT ''"),("notes","TEXT NOT NULL DEFAULT ''"),("active","INTEGER NOT NULL DEFAULT 1"),("created_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),("updated_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")],
            "costumes": [("vendor_id","INTEGER"),("name","TEXT NOT NULL DEFAULT ''"),("style_number","TEXT NOT NULL DEFAULT ''"),("color","TEXT NOT NULL DEFAULT ''"),("season","TEXT NOT NULL DEFAULT ''"),("category","TEXT NOT NULL DEFAULT ''"),("unit_cost","DOUBLE PRECISION NOT NULL DEFAULT 0"),("charge_amount","DOUBLE PRECISION NOT NULL DEFAULT 0"),("order_status","TEXT NOT NULL DEFAULT 'Planned'"),("tracking_number","TEXT NOT NULL DEFAULT ''"),("expected_date","TEXT NOT NULL DEFAULT ''"),("received_date","TEXT NOT NULL DEFAULT ''"),("notes","TEXT NOT NULL DEFAULT ''"),("active","INTEGER NOT NULL DEFAULT 1"),("created_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),("updated_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")],
            "costume_class_assignments": [("costume_id","INTEGER"),("class_id","INTEGER"),("recital_performance_id","INTEGER"),("notes","TEXT NOT NULL DEFAULT ''"),("created_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")],
            "student_costume_assignments": [("costume_id","INTEGER"),("class_id","INTEGER"),("student_id","INTEGER"),("family_id","INTEGER"),("costume_size","TEXT NOT NULL DEFAULT ''"),("tights_size","TEXT NOT NULL DEFAULT ''"),("shoe_size","TEXT NOT NULL DEFAULT ''"),("accessories","TEXT NOT NULL DEFAULT ''"),("assignment_status","TEXT NOT NULL DEFAULT 'Assigned'"),("alteration_status","TEXT NOT NULL DEFAULT 'Not Needed'"),("pickup_status","TEXT NOT NULL DEFAULT 'Not Ready'"),("billing_charge_id","INTEGER"),("notes","TEXT NOT NULL DEFAULT ''"),("assigned_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),("updated_at","TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")],
        }
        for table_name, columns in costume_tables.items():
            for column_name, column_definition in columns:
                cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {column_name} {column_definition}")

        recital_production_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("season", "TEXT NOT NULL DEFAULT ''"),
            ("venue", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Planning'"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("ticket_status", "TEXT NOT NULL DEFAULT 'Not On Sale'"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in recital_production_columns:
            cursor.execute(
                f"ALTER TABLE recital_productions ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        recital_show_columns = [
            ("production_id", "INTEGER"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("show_date", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("doors_open_time", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in recital_show_columns:
            cursor.execute(
                f"ALTER TABLE recital_shows ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        recital_performance_columns = [
            ("show_id", "INTEGER"),
            ("class_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("performance_order", "INTEGER NOT NULL DEFAULT 0"),
            ("performance_type", "TEXT NOT NULL DEFAULT 'Dance'"),
            ("duration_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ("music_title", "TEXT NOT NULL DEFAULT ''"),
            ("music_url", "TEXT NOT NULL DEFAULT ''"),
            ("music_status", "TEXT NOT NULL DEFAULT 'Missing'"),
            ("entrance_notes", "TEXT NOT NULL DEFAULT ''"),
            ("exit_notes", "TEXT NOT NULL DEFAULT ''"),
            ("costume_notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Planning'"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in recital_performance_columns:
            cursor.execute(
                f"ALTER TABLE recital_performances ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        recital_rehearsal_columns = [
            ("production_id", "INTEGER"),
            ("show_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("rehearsal_date", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("location", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in recital_rehearsal_columns:
            cursor.execute(
                f"ALTER TABLE recital_rehearsals ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        workflow_event_columns = [
            ("event_type", "TEXT NOT NULL DEFAULT ''"),
            ("source_module", "TEXT NOT NULL DEFAULT ''"),
            ("source_id", "TEXT NOT NULL DEFAULT ''"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("details", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in workflow_event_columns:
            cursor.execute(
                f"ALTER TABLE workflow_events ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        workflow_rule_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("event_type", "TEXT NOT NULL DEFAULT ''"),
            ("action_type", "TEXT NOT NULL DEFAULT 'dashboard_notification'"),
            ("title_template", "TEXT NOT NULL DEFAULT ''"),
            ("message_template", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in workflow_rule_columns:
            cursor.execute(
                f"ALTER TABLE workflow_rules ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        workflow_task_columns = [
            ("rule_id", "INTEGER"),
            ("event_id", "INTEGER"),
            ("task_type", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("payload", "TEXT NOT NULL DEFAULT ''"),
            ("scheduled_for", "TIMESTAMP"),
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("last_error", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("completed_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in workflow_task_columns:
            cursor.execute(
                f"ALTER TABLE workflow_tasks ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        notification_columns = [
            ("admin_user_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("message", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("source_module", "TEXT NOT NULL DEFAULT ''"),
            ("source_url", "TEXT NOT NULL DEFAULT ''"),
            ("read_at", "TIMESTAMP"),
            ("dismissed_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in notification_columns:
            cursor.execute(
                f"ALTER TABLE notifications ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        billing_charge_columns = [
            ("family_id", "INTEGER"),
            ("student_id", "INTEGER"),
            ("charge_type", "TEXT NOT NULL DEFAULT 'Tuition'"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("amount", "DOUBLE PRECISION NOT NULL DEFAULT 0"),
            ("due_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Open'"),
            ("reference", "TEXT NOT NULL DEFAULT ''"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("voided_at", "TIMESTAMP"),
            ("voided_by", "INTEGER"),
            ("void_reason", "TEXT NOT NULL DEFAULT ''"),
        ]
        for column_name, column_definition in billing_charge_columns:
            cursor.execute(
                f"ALTER TABLE billing_charges ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        billing_payment_columns = [
            ("family_id", "INTEGER"),
            ("amount", "DOUBLE PRECISION NOT NULL DEFAULT 0"),
            ("payment_method", "TEXT NOT NULL DEFAULT 'Cash'"),
            ("payment_date", "TEXT NOT NULL DEFAULT ''"),
            ("reference", "TEXT NOT NULL DEFAULT ''"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Posted'"),
            ("received_by", "INTEGER"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("voided_at", "TIMESTAMP"),
            ("voided_by", "INTEGER"),
            ("void_reason", "TEXT NOT NULL DEFAULT ''"),
        ]
        for column_name, column_definition in billing_payment_columns:
            cursor.execute(
                f"ALTER TABLE billing_payments ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        class_session_columns = [
            ("class_id", "INTEGER"),
            ("session_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("topic", "TEXT NOT NULL DEFAULT ''"),
            ("teacher_notes", "TEXT NOT NULL DEFAULT ''"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in class_session_columns:
            cursor.execute(
                f"ALTER TABLE class_sessions ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        attendance_columns = [
            ("session_id", "INTEGER"),
            ("student_id", "INTEGER"),
            ("status", "TEXT NOT NULL DEFAULT 'Unmarked'"),
            ("minutes_late", "INTEGER NOT NULL DEFAULT 0"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("marked_by", "INTEGER"),
            ("marked_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in attendance_columns:
            cursor.execute(
                f"ALTER TABLE attendance_records ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        teacher_columns = [
            ("admin_user_id", "INTEGER"),
            ("first_name", "TEXT NOT NULL DEFAULT ''"),
            ("last_name", "TEXT NOT NULL DEFAULT ''"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("bio", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in teacher_columns:
            cursor.execute(
                f"ALTER TABLE teachers ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        class_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("category", "TEXT NOT NULL DEFAULT ''"),
            ("level", "TEXT NOT NULL DEFAULT ''"),
            ("teacher_id", "INTEGER"),
            ("room", "TEXT NOT NULL DEFAULT ''"),
            ("day_of_week", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("capacity", "INTEGER NOT NULL DEFAULT 0"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("season", "TEXT NOT NULL DEFAULT ''"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in class_columns:
            cursor.execute(
                f"ALTER TABLE classes ADD COLUMN IF NOT EXISTS {column_name} {column_definition}"
            )

        admin_user_columns = [
            ("display_name", "TEXT NOT NULL DEFAULT 'Administrator'"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("password_hash", "TEXT NOT NULL DEFAULT ''"),
            ("role", "TEXT NOT NULL DEFAULT 'office_staff'"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("last_login_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in admin_user_columns:
            cursor.execute(f"ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS {column_name} {column_definition}")

        student_columns = [
            ("family_id", "INTEGER"),
            ("preferred_name", "TEXT NOT NULL DEFAULT ''"),
            ("birth_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Active'"),
            ("competition_team", "INTEGER NOT NULL DEFAULT 0"),
            ("photo_url", "TEXT NOT NULL DEFAULT ''"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("school", "TEXT NOT NULL DEFAULT ''"),
            ("grade", "TEXT NOT NULL DEFAULT ''"),
            ("leotard_size", "TEXT NOT NULL DEFAULT ''"),
            ("costume_size", "TEXT NOT NULL DEFAULT ''"),
            ("shoe_size", "TEXT NOT NULL DEFAULT ''"),
            ("warmup_size", "TEXT NOT NULL DEFAULT ''"),
            ("medical_notes", "TEXT NOT NULL DEFAULT ''"),
            ("general_notes", "TEXT NOT NULL DEFAULT ''"),
            ("tags", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in student_columns:
            cursor.execute(
                f"""
                ALTER TABLE students
                ADD COLUMN IF NOT EXISTS {column_name} {column_definition}
                """
            )

        customer_columns = [
            ("family_id", "INTEGER"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Active'"),
            ("tags", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("order_count", "INTEGER NOT NULL DEFAULT 0"),
            ("lifetime_value", "DOUBLE PRECISION NOT NULL DEFAULT 0"),
            ("last_order_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
            ("updated_at", "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ]
        for column_name, column_definition in customer_columns:
            cursor.execute(
                f"""
                ALTER TABLE customers
                ADD COLUMN IF NOT EXISTS {column_name} {column_definition}
                """
            )
    else:
        existing_section_canvas_columns = {row["name"] for row in cursor.execute("PRAGMA table_info(ticket_section_layouts)").fetchall()}
        for column_name, column_definition in [
            ("x_pos", "INTEGER NOT NULL DEFAULT 400"),
            ("y_pos", "INTEGER NOT NULL DEFAULT 250"),
            ("width_px", "INTEGER NOT NULL DEFAULT 600"),
            ("height_px", "INTEGER NOT NULL DEFAULT 220"),
            ("rotation_deg", "INTEGER NOT NULL DEFAULT 0"),
            ("z_index", "INTEGER NOT NULL DEFAULT 10"),
        ]:
            if column_name not in existing_section_canvas_columns:
                cursor.execute(f"ALTER TABLE ticket_section_layouts ADD COLUMN {column_name} {column_definition}")
        existing_object_canvas_columns = {row["name"] for row in cursor.execute("PRAGMA table_info(ticket_venue_objects)").fetchall()}
        for column_name, column_definition in [
            ("x_pos", "INTEGER NOT NULL DEFAULT 500"),
            ("y_pos", "INTEGER NOT NULL DEFAULT 800"),
            ("width_px", "INTEGER NOT NULL DEFAULT 180"),
            ("height_px", "INTEGER NOT NULL DEFAULT 90"),
            ("rotation_deg", "INTEGER NOT NULL DEFAULT 0"),
            ("z_index", "INTEGER NOT NULL DEFAULT 20"),
            ("shape", "TEXT NOT NULL DEFAULT 'Rectangle'"),
        ]:
            if column_name not in existing_object_canvas_columns:
                cursor.execute(f"ALTER TABLE ticket_venue_objects ADD COLUMN {column_name} {column_definition}")

        existing_customer_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(customers)"
            ).fetchall()
        }
        sqlite_costume_tables = {
            "costume_vendors": [("name","TEXT NOT NULL DEFAULT ''"),("website","TEXT NOT NULL DEFAULT ''"),("contact_name","TEXT NOT NULL DEFAULT ''"),("email","TEXT NOT NULL DEFAULT ''"),("phone","TEXT NOT NULL DEFAULT ''"),("notes","TEXT NOT NULL DEFAULT ''"),("active","INTEGER NOT NULL DEFAULT 1"),("created_at","TIMESTAMP"),("updated_at","TIMESTAMP")],
            "costumes": [("vendor_id","INTEGER"),("name","TEXT NOT NULL DEFAULT ''"),("style_number","TEXT NOT NULL DEFAULT ''"),("color","TEXT NOT NULL DEFAULT ''"),("season","TEXT NOT NULL DEFAULT ''"),("category","TEXT NOT NULL DEFAULT ''"),("unit_cost","REAL NOT NULL DEFAULT 0"),("charge_amount","REAL NOT NULL DEFAULT 0"),("order_status","TEXT NOT NULL DEFAULT 'Planned'"),("tracking_number","TEXT NOT NULL DEFAULT ''"),("expected_date","TEXT NOT NULL DEFAULT ''"),("received_date","TEXT NOT NULL DEFAULT ''"),("notes","TEXT NOT NULL DEFAULT ''"),("active","INTEGER NOT NULL DEFAULT 1"),("created_at","TIMESTAMP"),("updated_at","TIMESTAMP")],
            "costume_class_assignments": [("costume_id","INTEGER"),("class_id","INTEGER"),("recital_performance_id","INTEGER"),("notes","TEXT NOT NULL DEFAULT ''"),("created_at","TIMESTAMP")],
            "student_costume_assignments": [("costume_id","INTEGER"),("class_id","INTEGER"),("student_id","INTEGER"),("family_id","INTEGER"),("costume_size","TEXT NOT NULL DEFAULT ''"),("tights_size","TEXT NOT NULL DEFAULT ''"),("shoe_size","TEXT NOT NULL DEFAULT ''"),("accessories","TEXT NOT NULL DEFAULT ''"),("assignment_status","TEXT NOT NULL DEFAULT 'Assigned'"),("alteration_status","TEXT NOT NULL DEFAULT 'Not Needed'"),("pickup_status","TEXT NOT NULL DEFAULT 'Not Ready'"),("billing_charge_id","INTEGER"),("notes","TEXT NOT NULL DEFAULT ''"),("assigned_at","TIMESTAMP"),("updated_at","TIMESTAMP")],
        }
        for table_name, columns in sqlite_costume_tables.items():
            existing = {row["name"] for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()}
            for column_name, column_definition in columns:
                if column_name not in existing:
                    cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}")

        existing_recital_production_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(recital_productions)").fetchall()
        }
        sqlite_recital_production_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("season", "TEXT NOT NULL DEFAULT ''"),
            ("venue", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Planning'"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("ticket_status", "TEXT NOT NULL DEFAULT 'Not On Sale'"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_recital_production_columns:
            if column_name not in existing_recital_production_columns:
                cursor.execute(f"ALTER TABLE recital_productions ADD COLUMN {column_name} {column_definition}")

        existing_recital_show_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(recital_shows)").fetchall()
        }
        sqlite_recital_show_columns = [
            ("production_id", "INTEGER"),
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("show_date", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("doors_open_time", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_recital_show_columns:
            if column_name not in existing_recital_show_columns:
                cursor.execute(f"ALTER TABLE recital_shows ADD COLUMN {column_name} {column_definition}")

        existing_recital_performance_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(recital_performances)").fetchall()
        }
        sqlite_recital_performance_columns = [
            ("show_id", "INTEGER"),
            ("class_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("performance_order", "INTEGER NOT NULL DEFAULT 0"),
            ("performance_type", "TEXT NOT NULL DEFAULT 'Dance'"),
            ("duration_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ("music_title", "TEXT NOT NULL DEFAULT ''"),
            ("music_url", "TEXT NOT NULL DEFAULT ''"),
            ("music_status", "TEXT NOT NULL DEFAULT 'Missing'"),
            ("entrance_notes", "TEXT NOT NULL DEFAULT ''"),
            ("exit_notes", "TEXT NOT NULL DEFAULT ''"),
            ("costume_notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Planning'"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_recital_performance_columns:
            if column_name not in existing_recital_performance_columns:
                cursor.execute(f"ALTER TABLE recital_performances ADD COLUMN {column_name} {column_definition}")

        existing_recital_rehearsal_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(recital_rehearsals)").fetchall()
        }
        sqlite_recital_rehearsal_columns = [
            ("production_id", "INTEGER"),
            ("show_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("rehearsal_date", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("location", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_recital_rehearsal_columns:
            if column_name not in existing_recital_rehearsal_columns:
                cursor.execute(f"ALTER TABLE recital_rehearsals ADD COLUMN {column_name} {column_definition}")

        existing_workflow_event_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(workflow_events)").fetchall()
        }
        sqlite_workflow_event_columns = [
            ("event_type", "TEXT NOT NULL DEFAULT ''"),
            ("source_module", "TEXT NOT NULL DEFAULT ''"),
            ("source_id", "TEXT NOT NULL DEFAULT ''"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("details", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_workflow_event_columns:
            if column_name not in existing_workflow_event_columns:
                cursor.execute(f"ALTER TABLE workflow_events ADD COLUMN {column_name} {column_definition}")

        existing_workflow_rule_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(workflow_rules)").fetchall()
        }
        sqlite_workflow_rule_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("event_type", "TEXT NOT NULL DEFAULT ''"),
            ("action_type", "TEXT NOT NULL DEFAULT 'dashboard_notification'"),
            ("title_template", "TEXT NOT NULL DEFAULT ''"),
            ("message_template", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_workflow_rule_columns:
            if column_name not in existing_workflow_rule_columns:
                cursor.execute(f"ALTER TABLE workflow_rules ADD COLUMN {column_name} {column_definition}")

        existing_workflow_task_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(workflow_tasks)").fetchall()
        }
        sqlite_workflow_task_columns = [
            ("rule_id", "INTEGER"),
            ("event_id", "INTEGER"),
            ("task_type", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("payload", "TEXT NOT NULL DEFAULT ''"),
            ("scheduled_for", "TIMESTAMP"),
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("last_error", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP"),
            ("completed_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_workflow_task_columns:
            if column_name not in existing_workflow_task_columns:
                cursor.execute(f"ALTER TABLE workflow_tasks ADD COLUMN {column_name} {column_definition}")

        existing_notification_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(notifications)").fetchall()
        }
        sqlite_notification_columns = [
            ("admin_user_id", "INTEGER"),
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("message", "TEXT NOT NULL DEFAULT ''"),
            ("severity", "TEXT NOT NULL DEFAULT 'info'"),
            ("source_module", "TEXT NOT NULL DEFAULT ''"),
            ("source_url", "TEXT NOT NULL DEFAULT ''"),
            ("read_at", "TIMESTAMP"),
            ("dismissed_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_notification_columns:
            if column_name not in existing_notification_columns:
                cursor.execute(f"ALTER TABLE notifications ADD COLUMN {column_name} {column_definition}")

        existing_billing_charge_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(billing_charges)"
            ).fetchall()
        }
        sqlite_billing_charge_columns = [
            ("family_id", "INTEGER"),
            ("student_id", "INTEGER"),
            ("charge_type", "TEXT NOT NULL DEFAULT 'Tuition'"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("amount", "REAL NOT NULL DEFAULT 0"),
            ("due_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Open'"),
            ("reference", "TEXT NOT NULL DEFAULT ''"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP"),
            ("voided_at", "TIMESTAMP"),
            ("voided_by", "INTEGER"),
            ("void_reason", "TEXT NOT NULL DEFAULT ''"),
        ]
        for column_name, column_definition in sqlite_billing_charge_columns:
            if column_name not in existing_billing_charge_columns:
                cursor.execute(
                    f"ALTER TABLE billing_charges ADD COLUMN {column_name} {column_definition}"
                )

        existing_billing_payment_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(billing_payments)"
            ).fetchall()
        }
        sqlite_billing_payment_columns = [
            ("family_id", "INTEGER"),
            ("amount", "REAL NOT NULL DEFAULT 0"),
            ("payment_method", "TEXT NOT NULL DEFAULT 'Cash'"),
            ("payment_date", "TEXT NOT NULL DEFAULT ''"),
            ("reference", "TEXT NOT NULL DEFAULT ''"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Posted'"),
            ("received_by", "INTEGER"),
            ("created_at", "TIMESTAMP"),
            ("voided_at", "TIMESTAMP"),
            ("voided_by", "INTEGER"),
            ("void_reason", "TEXT NOT NULL DEFAULT ''"),
        ]
        for column_name, column_definition in sqlite_billing_payment_columns:
            if column_name not in existing_billing_payment_columns:
                cursor.execute(
                    f"ALTER TABLE billing_payments ADD COLUMN {column_name} {column_definition}"
                )

        existing_class_session_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(class_sessions)"
            ).fetchall()
        }
        sqlite_class_session_columns = [
            ("class_id", "INTEGER"),
            ("session_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Scheduled'"),
            ("topic", "TEXT NOT NULL DEFAULT ''"),
            ("teacher_notes", "TEXT NOT NULL DEFAULT ''"),
            ("created_by", "INTEGER"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_class_session_columns:
            if column_name not in existing_class_session_columns:
                cursor.execute(
                    f"ALTER TABLE class_sessions ADD COLUMN {column_name} {column_definition}"
                )

        existing_attendance_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(attendance_records)"
            ).fetchall()
        }
        sqlite_attendance_columns = [
            ("session_id", "INTEGER"),
            ("student_id", "INTEGER"),
            ("status", "TEXT NOT NULL DEFAULT 'Unmarked'"),
            ("minutes_late", "INTEGER NOT NULL DEFAULT 0"),
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("marked_by", "INTEGER"),
            ("marked_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_attendance_columns:
            if column_name not in existing_attendance_columns:
                cursor.execute(
                    f"ALTER TABLE attendance_records ADD COLUMN {column_name} {column_definition}"
                )

        existing_teacher_columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(teachers)").fetchall()
        }
        sqlite_teacher_columns = [
            ("admin_user_id", "INTEGER"),
            ("first_name", "TEXT NOT NULL DEFAULT ''"),
            ("last_name", "TEXT NOT NULL DEFAULT ''"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("bio", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_teacher_columns:
            if column_name not in existing_teacher_columns:
                cursor.execute(
                    f"ALTER TABLE teachers ADD COLUMN {column_name} {column_definition}"
                )

        existing_class_columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(classes)").fetchall()
        }
        sqlite_class_columns = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("category", "TEXT NOT NULL DEFAULT ''"),
            ("level", "TEXT NOT NULL DEFAULT ''"),
            ("teacher_id", "INTEGER"),
            ("room", "TEXT NOT NULL DEFAULT ''"),
            ("day_of_week", "TEXT NOT NULL DEFAULT ''"),
            ("start_time", "TEXT NOT NULL DEFAULT ''"),
            ("end_time", "TEXT NOT NULL DEFAULT ''"),
            ("capacity", "INTEGER NOT NULL DEFAULT 0"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("season", "TEXT NOT NULL DEFAULT ''"),
            ("description", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_class_columns:
            if column_name not in existing_class_columns:
                cursor.execute(
                    f"ALTER TABLE classes ADD COLUMN {column_name} {column_definition}"
                )

        existing_admin_user_columns = {
            row["name"] for row in cursor.execute("PRAGMA table_info(admin_users)").fetchall()
        }
        sqlite_admin_user_columns = [
            ("display_name", "TEXT NOT NULL DEFAULT 'Administrator'"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("password_hash", "TEXT NOT NULL DEFAULT ''"),
            ("role", "TEXT NOT NULL DEFAULT 'office_staff'"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
            ("last_login_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_admin_user_columns:
            if column_name not in existing_admin_user_columns:
                cursor.execute(f"ALTER TABLE admin_users ADD COLUMN {column_name} {column_definition}")

        existing_student_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(students)"
            ).fetchall()
        }
        sqlite_student_columns = [
            ("family_id", "INTEGER"),
            ("preferred_name", "TEXT NOT NULL DEFAULT ''"),
            ("birth_date", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Active'"),
            ("competition_team", "INTEGER NOT NULL DEFAULT 0"),
            ("photo_url", "TEXT NOT NULL DEFAULT ''"),
            ("email", "TEXT NOT NULL DEFAULT ''"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("school", "TEXT NOT NULL DEFAULT ''"),
            ("grade", "TEXT NOT NULL DEFAULT ''"),
            ("leotard_size", "TEXT NOT NULL DEFAULT ''"),
            ("costume_size", "TEXT NOT NULL DEFAULT ''"),
            ("shoe_size", "TEXT NOT NULL DEFAULT ''"),
            ("warmup_size", "TEXT NOT NULL DEFAULT ''"),
            ("medical_notes", "TEXT NOT NULL DEFAULT ''"),
            ("general_notes", "TEXT NOT NULL DEFAULT ''"),
            ("tags", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_student_columns:
            if column_name not in existing_student_columns:
                cursor.execute(
                    f"""
                    ALTER TABLE students
                    ADD COLUMN {column_name} {column_definition}
                    """
                )

        sqlite_customer_columns = [
            ("family_id", "INTEGER"),
            ("phone", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'Active'"),
            ("tags", "TEXT NOT NULL DEFAULT ''"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("order_count", "INTEGER NOT NULL DEFAULT 0"),
            ("lifetime_value", "REAL NOT NULL DEFAULT 0"),
            ("last_order_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
        ]
        for column_name, column_definition in sqlite_customer_columns:
            if column_name not in existing_customer_columns:
                cursor.execute(
                    f"""
                    ALTER TABLE customers
                    ADD COLUMN {column_name} {column_definition}
                    """
                )

    # Ticketing V1.4 safe layout upgrades.
    if connection.backend == "postgresql":
        cursor.execute("ALTER TABLE ticket_row_layouts ADD COLUMN IF NOT EXISTS seat_direction TEXT NOT NULL DEFAULT 'Low Left'")
    else:
        ticket_row_columns = {row["name"] for row in cursor.execute("PRAGMA table_info(ticket_row_layouts)").fetchall()}
        if "seat_direction" not in ticket_row_columns:
            cursor.execute("ALTER TABLE ticket_row_layouts ADD COLUMN seat_direction TEXT NOT NULL DEFAULT 'Low Left'")

    # Early PostgreSQL versions may have created these date fields as TEXT.
    # Convert them to proper TIMESTAMP columns before dashboard queries run.
    if connection.backend == "postgresql":
        for table_name in ("orders", "activity_log", "announcements"):
            column_type = cursor.execute(
                """
                SELECT data_type
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = ?
                  AND column_name = 'created_at'
                """,
                (table_name,),
            ).fetchone()

            if column_type and column_type["data_type"] in (
                "text",
                "character varying",
            ):
                cursor.execute(
                    f"""
                    ALTER TABLE {table_name}
                    ALTER COLUMN created_at TYPE TIMESTAMP
                    USING CASE
                        WHEN created_at IS NULL
                          OR BTRIM(created_at::text) = ''
                        THEN CURRENT_TIMESTAMP
                        ELSE created_at::timestamp
                    END
                    """
                )

    if cursor.execute("SELECT COUNT(*) AS count FROM products").fetchone()["count"] == 0:
        starter_products = [
            (
                "Stage Starz Team Jersey", "Apparel",
                "Moisture-wicking team jersey made for dance, stage, and studio events.",
                32.00, 28.00, 5.00, 14,
                "Youth S,Youth M,Youth L,Adult S,Adult M,Adult L,Adult XL",
                "Black,Purple,Teal", 1, 1, 1, "", "👕"
            ),
            (
                "Signature Dance Jacket", "Apparel",
                "Form-fitting four-way stretch jacket for dancers and team members.",
                55.00, None, 5.00, 9,
                "Youth S,Youth M,Youth L,Adult S,Adult M,Adult L,Adult XL",
                "Black,Purple", 1, 1, 1, "", "🧥"
            ),
            (
                "Stage Starz Duffle Bag", "Bags",
                "Durable dance bag with shoulder strap and room for shoes and apparel.",
                38.00, None, 6.00, 6,
                "One Size", "Black,Purple,Teal", 1, 1, 1, "", "👜"
            ),
        ]
        cursor.executemany(
            """
            INSERT INTO products (
                name, category, description, price, sale_price,
                fulfillment_fee, stock, sizes, colors, show_color,
                allow_name, active, image_url, emoji
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            starter_products,
        )

    defaults = {
        "store_name": "Stardust Ship-it-Shop",
        "order_email": "stagestarzacademy@gmail.com",
        "venmo_username": "@StageStarzDance",
        "name_fee": "10.00",
        "sales_tax_rate": "0.06",
        "customer_shipping_fee": "0.00",
        "allow_customer_shipping": "1",
    }
    for key, value in defaults.items():
        cursor.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO NOTHING
            """,
            (key, value),
        )

    homepage_defaults = {
        "announcement_enabled": "1",
        "announcement_text": "Fall registration is now open!",
        "hero_kicker": "Dance. Grow. Shine.",
        "hero_title": "Where every dancer gets their moment to shine.",
        "hero_subtitle": "Recreational and competitive dance training for ages 3 and up in Temperance, Michigan.",
        "hero_image": "",
        "primary_button_text": "Explore Classes",
        "primary_button_link": "classes.html",
        "secondary_button_text": "Register Now",
        "secondary_button_link": "registration.html",
        "countdown_enabled": "0",
        "countdown_label": "Fall Classes Begin In",
        "countdown_date": "",
    }
    for key, value in homepage_defaults.items():
        cursor.execute(
            """
            INSERT INTO homepage_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO NOTHING
            """,
            (key, value),
        )

    connection.commit()
    connection.close()
