PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username VARCHAR(50) UNIQUE NOT NULL,
    password VARCHAR(255) NOT NULL,
    role TEXT CHECK (role IN ('student', 'teacher', 'admin')) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS teachers (
    id INTEGER PRIMARY KEY,
    user_id INT NOT NULL,
    name VARCHAR(100) NOT NULL,
    employee_number VARCHAR(50) UNIQUE NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY,
    course_name VARCHAR(200) NOT NULL,
    course_code VARCHAR(50) UNIQUE NOT NULL,
    teacher_id INT,
    FOREIGN KEY (teacher_id) REFERENCES teachers(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY,
    class_name VARCHAR(100) NOT NULL,
    course_id INT,
    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    user_id INT NOT NULL,
    name VARCHAR(100) NOT NULL,
    student_number VARCHAR(50) UNIQUE NOT NULL,
    class_id INT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS class_sessions (
    id INTEGER PRIMARY KEY,
    course_id INT NOT NULL,
    date DATE NOT NULL,
    time_slot VARCHAR(50) NOT NULL,
    location VARCHAR(200),
    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attendance_rules (
    id INTEGER PRIMARY KEY,
    rule_name VARCHAR(100) NOT NULL,
    late_threshold_min INT DEFAULT 15,
    absent_threshold_min INT DEFAULT 30,
    teacher_id INT,
    FOREIGN KEY (teacher_id) REFERENCES teachers(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS attendance_events (
    id INTEGER PRIMARY KEY,
    class_session_id INT NOT NULL,
    class_id INT NULL,
    rule_id INT,
    start_time TIMESTAMP NULL,
    end_time TIMESTAMP NULL,
    FOREIGN KEY (class_session_id) REFERENCES class_sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE SET NULL,
    FOREIGN KEY (rule_id) REFERENCES attendance_rules(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS student_attendance (
    id INTEGER PRIMARY KEY,
    event_id INT NOT NULL,
    student_id INT NOT NULL,
    status TEXT CHECK (status IN ('present', 'late', 'absent', 'early_leave')) NOT NULL,
    is_late TINYINT(1) DEFAULT 0,
    is_early_leave TINYINT(1) DEFAULT 0,
    seen_start TINYINT(1) DEFAULT 0,
    seen_middle TINYINT(1) DEFAULT 0,
    seen_end TINYINT(1) DEFAULT 0,
    first_seen_phase TEXT CHECK (first_seen_phase IN ('S','M','E')) NULL,
    last_seen_phase TEXT CHECK (last_seen_phase IN ('S','M','E')) NULL,
    checkin_time TIMESTAMP NULL,
    confidence REAL,
    UNIQUE (event_id, student_id),
    FOREIGN KEY (event_id) REFERENCES attendance_events(id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attendance_audits (
    id INTEGER PRIMARY KEY,
    attendance_id INT NOT NULL,
    teacher_id INT NOT NULL,
    previous_status VARCHAR(20),
    new_status VARCHAR(20) NOT NULL,
    change_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    FOREIGN KEY (attendance_id) REFERENCES student_attendance(id) ON DELETE CASCADE,
    FOREIGN KEY (teacher_id) REFERENCES teachers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attendance_checkpoints (
    id INTEGER PRIMARY KEY,
    event_id INT NOT NULL,
    phase TEXT CHECK (phase IN ('S','M','E')) NOT NULL,
    check_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    recognized_names_json LONGTEXT,
    recognized_count INT DEFAULT 0,
    UNIQUE (event_id, phase),
    FOREIGN KEY (event_id) REFERENCES attendance_events(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS leave_requests (
    id INTEGER PRIMARY KEY,
    student_id INT NOT NULL,
    class_id INT NOT NULL,
    course_id INT NULL,
    leave_date DATE NOT NULL,
    reason VARCHAR(500) NULL,
    status TEXT CHECK (status IN ('pending', 'approved', 'rejected')) NOT NULL DEFAULT 'approved',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    approved_at TIMESTAMP NULL,
    approved_by INT NULL,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE,
    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS student_teacher_messages (
    id INTEGER PRIMARY KEY,
    student_id INT NOT NULL,
    course_id INT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    sender_user_id INT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE SET NULL,
    FOREIGN KEY (sender_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS student_teacher_messages (
    id INTEGER PRIMARY KEY,
    student_id INT NOT NULL,
    course_id INT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    sender_user_id INT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE SET NULL,
    FOREIGN KEY (sender_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_stm_student_created ON student_teacher_messages(student_id, created_at);
