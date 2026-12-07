"""Local SQLite setup and entirely fictional demo data."""
from datetime import date, datetime, time, timedelta
from pathlib import Path
import sqlite3

from werkzeug.security import generate_password_hash


DEMO_PASSWORD = "attendance-demo"
STUDENTS = (
    ("林见星", "DEMO-S001", 1),
    ("周望岚", "DEMO-S002", 1),
    ("许知澄", "DEMO-S003", 1),
    ("陈听澜", "DEMO-S004", 1),
    ("梁栖禾", "DEMO-S005", 2),
    ("沈云帆", "DEMO-S006", 2),
)

sqlite3.register_adapter(date, date.isoformat)
sqlite3.register_adapter(datetime, lambda value: value.isoformat(sep=" "))
sqlite3.register_converter("DATE", lambda value: date.fromisoformat(value.decode()))
sqlite3.register_converter("TIMESTAMP", lambda value: datetime.fromisoformat(value.decode()))


class DatabaseConnection(sqlite3.Connection):
    def cursor(self, dictionary=False):
        cursor = super().cursor()
        if dictionary:
            cursor.row_factory = lambda cur, row: dict(zip((col[0] for col in cur.description), row))
        return cursor


def connect(path):
    connection = sqlite3.connect(
        path, factory=DatabaseConnection, detect_types=sqlite3.PARSE_DECLTYPES, timeout=10
    )
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect(path)
    try:
        connection.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return
            seed(connection)
    finally:
        connection.close()


def seed(connection):
    password_hash = generate_password_hash(DEMO_PASSWORD, method='pbkdf2:sha256')
    connection.execute(
        "INSERT INTO users (id, username, password, role) VALUES (1, ?, ?, 'teacher')",
        ("DEMO-T001", password_hash),
    )
    connection.execute(
        "INSERT INTO teachers (id, user_id, name, employee_number) VALUES (1, 1, ?, ?)",
        ("顾知遥", "DEMO-T001"),
    )
    connection.executemany(
        "INSERT INTO courses (id, course_name, course_code, teacher_id) VALUES (?, ?, ?, 1)",
        [(1, "数据分析导论", "DEMO-101"), (2, "交互设计实践", "DEMO-202")],
    )
    connection.executemany(
        "INSERT INTO classes (id, class_name, course_id) VALUES (?, ?, ?)",
        [(1, "示例班 A", 1), (2, "示例班 B", 2)],
    )
    connection.execute(
        "INSERT INTO attendance_rules (id, rule_name, teacher_id) VALUES (1, '示例考勤规则', 1)"
    )
    for student_id, (name, number, class_id) in enumerate(STUDENTS, start=1):
        user_id = student_id + 1
        connection.execute(
            "INSERT INTO users (id, username, password, role) VALUES (?, ?, ?, 'student')",
            (user_id, number, password_hash),
        )
        connection.execute(
            "INSERT INTO students (id, user_id, name, student_number, class_id) VALUES (?, ?, ?, ?, ?)",
            (student_id, user_id, name, number, class_id),
        )

    # Relative dates keep the rolling window useful whenever a fresh demo is launched.
    today = date.today()
    for offset in range(4, 0, -1):
        day = today - timedelta(days=offset)
        session_id = connection.execute(
            "INSERT INTO class_sessions (course_id, date, time_slot, location) VALUES (1, ?, ?, ?)",
            (day, "09:00–10:00", "演示楼 A-01"),
        ).lastrowid
        start = datetime.combine(day, time(9))
        end = datetime.combine(day, time(10))
        event_id = connection.execute(
            """INSERT INTO attendance_events (class_session_id, class_id, rule_id, start_time, end_time)
               VALUES (?, 1, 1, ?, ?)""",
            (session_id, start, end),
        ).lastrowid
        for student_id, status in enumerate(
            ("present", "late" if offset in (2, 4) else "present",
             "early_leave" if offset == 3 else "present", "absent" if offset in (1, 3) else "present"),
            start=1,
        ):
            flags = {
                "present": (1, 1, 1, "S", "E"),
                "late": (0, 1, 1, "M", "E"),
                "early_leave": (1, 1, 0, "S", "M"),
                "absent": (0, 0, 0, None, None),
            }[status]
            checkin = None if status == "absent" else start + timedelta(minutes=20 if status == "late" else 0)
            connection.execute(
                """INSERT INTO student_attendance
                   (event_id, student_id, status, is_late, is_early_leave,
                    seen_start, seen_middle, seen_end, first_seen_phase, last_seen_phase, checkin_time)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (event_id, student_id, status, status == "late", status == "early_leave", *flags, checkin),
            )
        for phase, check_time in zip("SME", (start, start + timedelta(minutes=20), end)):
            column = {"S": "seen_start", "M": "seen_middle", "E": "seen_end"}[phase]
            count = connection.execute(
                f"SELECT COUNT(*) FROM student_attendance WHERE event_id = ? AND {column} = 1",
                (event_id,),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO attendance_checkpoints (event_id, phase, check_time, recognized_count)
                   VALUES (?, ?, ?, ?)""",
                (event_id, phase, check_time, count),
            )
    connection.execute(
        """INSERT INTO leave_requests (student_id, class_id, course_id, leave_date, reason, approved_at, approved_by)
           VALUES (4, 1, 1, ?, '示例请假', ?, 1)""",
        (today - timedelta(days=3), datetime.now()),
    )
