"""Smart Attendance System local demonstration."""
import argparse
import base64
import binascii
from datetime import datetime, timedelta
from functools import lru_cache
import json
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any, Dict, Optional, Tuple

from flask import Flask, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from database import DEMO_PASSWORD, connect, initialize


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / 'frontend'
app = Flask(__name__, static_folder=None)
app.config.update(
    SECRET_KEY=secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE='Strict',
    MAX_CONTENT_LENGTH=12 * 1024 * 1024,
    DATABASE=Path(os.environ.get('ATTENDANCE_DB', ROOT / '.local' / 'attendance.sqlite3')),
    FACE_REGISTER_DIR=os.environ.get('ATTENDANCE_FACE_REGISTER_DIR'),
    ASSETS=Path(os.environ.get('ATTENDANCE_ASSETS_DIR', FRONTEND / 'assets')),
)

PHASE_MAP = {'start': 'S', 'middle': 'M', 'end': 'E', 'S': 'S', 'M': 'M', 'E': 'E'}


def get_db_connection():
    return connect(app.config['DATABASE'])


def get_active_semester_query_range() -> Tuple[Any, Any, str]:
    today = datetime.now().date()
    start = today.replace(month=1 if today.month < 7 else 7, day=1)
    return start, today, '演示学期'


@app.before_request
def require_session():
    if not request.path.startswith('/api/') or request.path == '/api/auth/login':
        return
    user = session.get('user')
    if not user:
        return jsonify(error='请先登录演示账号'), 401
    if user['role'] == 'teacher':
        return
    if user['role'] == 'student' and (
        request.endpoint in {'logout', 'get_courses', 'get_leave_requests', 'create_leave_request', 'get_academic_calendar'}
        or (request.endpoint == 'get_student_messages' and request.args.get('student_id', type=int) == user['id'])
        or (request.endpoint == 'get_student_attendance' and request.view_args['student_id'] == user['id'])
    ):
        return
    return jsonify(error='当前演示账号无权访问'), 403


@app.post('/api/auth/logout')
def logout():
    session.clear()
    return jsonify(success=True)


@app.get('/')
@app.get('/login-page.html')
def login_page():
    return send_from_directory(FRONTEND, 'login-page.html')


@app.get('/teacher-demo.html')
@app.get('/student-demo.html')
def dashboard_page():
    role = 'teacher' if request.path == '/teacher-demo.html' else 'student'
    if session.get('user', {}).get('role') != role:
        return '', 302, {'Location': '/'}
    return send_from_directory(FRONTEND, request.path.removeprefix('/'))


@app.get('/assets/<path:name>')
def assets(name):
    return send_from_directory(app.config['ASSETS'], name)


@app.get('/api/demo/options')
def demo_options():
    return jsonify(photoRecognition=bool(app.config['FACE_REGISTER_DIR']))


@lru_cache(maxsize=1)
def load_recognizer(register_dir):
    from face_recognition import get_register_features, recognize_faces_in_image

    get_register_features(register_dir)
    return recognize_faces_in_image


def match_group_image(encoded, register_dir):
    if not isinstance(encoded, str) or ',' not in encoded:
        raise ValueError('请上传有效图片')
    try:
        image = base64.b64decode(encoded.split(',', 1)[1], validate=True)
    except binascii.Error as error:
        raise ValueError('请上传有效图片') from error
    recognize = load_recognizer(register_dir)
    with TemporaryDirectory(prefix='attendance-image-') as scratch:
        path = Path(scratch) / 'capture.jpg'
        path.write_bytes(image)
        _, matches, _ = recognize(str(path), distance_mode='cosine', threshold=0.45)
    result = {}
    for face in matches:
        if face['confidence'] >= 0.30:
            name = face['name']
            result[name] = max(result.get(name, 0), face['confidence'])
    return result


@app.post('/api/attendance/recognize')
def recognize_attendance():
    data = request.get_json()
    phase = normalize_phase(data.get('phase'))
    event_id = data.get('eventId')
    if type(event_id) is not int or not phase:
        return jsonify(error='请选择点名阶段和考勤场次'), 400
    simulated = data.get('sample') is True
    matches = {}
    if not simulated:
        register_dir = app.config['FACE_REGISTER_DIR']
        if not register_dir:
            return jsonify(error='本次演示仅支持示例采集'), 400
        try:
            matches = match_group_image(data.get('image'), register_dir)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except (ImportError, OSError, RuntimeError):
            app.logger.exception('Could not initialize optional face recognition')
            return jsonify(error='本地识别组件或模型未就绪'), 503

    connection = get_db_connection()
    try:
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            cursor = connection.cursor(dictionary=True)
            cursor.execute('SELECT end_time FROM attendance_events WHERE id = ?', (event_id,))
            event = cursor.fetchone()
            if not event:
                return jsonify(error='考勤场次不存在'), 404
            if event['end_time']:
                return jsonify(error='本次考勤已确认'), 409
            cursor.execute(
                'SELECT phase FROM attendance_checkpoints WHERE event_id = ? ORDER BY id DESC LIMIT 1',
                (event_id,),
            )
            previous = cursor.fetchone()
            if previous and 'SME'.index(phase) <= 'SME'.index(previous['phase']):
                return jsonify(error='请选择尚未采集的后续阶段'), 409
            cursor.execute(
                '''SELECT s.id, s.student_number
                   FROM student_attendance sa JOIN students s ON s.id = sa.student_id
                   WHERE sa.event_id = ? ORDER BY s.id''',
                (event_id,),
            )
            roster = cursor.fetchall()
            if simulated:
                # The first student attends all phases, the second arrives late,
                # the third leaves early, and the fourth is absent unless on leave.
                indices = {'S': (0, 2), 'M': (0, 1, 2), 'E': (0, 1)}[phase]
                matches = {roster[i]['student_number']: None for i in indices if i < len(roster)}
            timestamp = datetime.now()
            ids = []
            column = {'S': 'seen_start', 'M': 'seen_middle', 'E': 'seen_end'}[phase]
            for student in roster:
                number = student['student_number']
                if number not in matches:
                    continue
                ids.append(student['id'])
                cursor.execute(
                    f'''UPDATE student_attendance SET {column} = 1,
                        checkin_time = COALESCE(checkin_time, ?), confidence = ?,
                        first_seen_phase = COALESCE(first_seen_phase, ?), last_seen_phase = ?
                        WHERE event_id = ? AND student_id = ?''',
                    (timestamp, matches[number], phase, phase, event_id, student['id']),
                )
            cursor.execute(
                '''INSERT INTO attendance_checkpoints (event_id, phase, check_time, recognized_count)
                   VALUES (?, ?, ?, ?)''',
                (event_id, phase, timestamp, len(ids)),
            )
            recompute_event_attendance(cursor, event_id)
            records, summary = get_event_records_and_summary(cursor, event_id)
            return jsonify(success=True, results=records, summary=summary,
                           recognizedCount=len(ids), simulated=simulated)
    finally:
        connection.close()


def normalize_phase(phase_raw: Optional[str]) -> Optional[str]:
    """将前端 phase 转为 S/M/E。"""
    if not phase_raw:
        return None
    return PHASE_MAP.get(str(phase_raw))


def recompute_event_attendance(cursor, event_id: int):
    """根据轮次签到情况重算本场次最终状态与双标签。"""
    cursor.execute('''
        SELECT phase FROM attendance_checkpoints
        WHERE event_id = ?
        ORDER BY check_time ASC, id ASC
    ''', (event_id,))
    phase_rows = cursor.fetchall()
    if not phase_rows:
        return

    def _checkpoint_phase(row) -> str:
        p = row['phase'] if isinstance(row, dict) else row[0]
        return str(p).strip()

    # 首次点名时段：整条时间线上第一条 checkpoint（迟到参照）
    first_phase = _checkpoint_phase(phase_rows[0])
    # 末次点名时段：必须取「最后一条 checkpoint」的 phase。
    # 若误用「各时段首次出现」列表的末尾，在存在 S→M→E→M 这类顺序时会错把早退判成看 E 而非最后一次 M。
    last_phase = _checkpoint_phase(phase_rows[-1])

    cursor.execute('''
        SELECT id, seen_start, seen_middle, seen_end, first_seen_phase, last_seen_phase, status
        FROM student_attendance
        WHERE event_id = ?
    ''', (event_id,))
    rows = cursor.fetchall()

    for row in rows:
        cursor.execute('SELECT 1 FROM attendance_audits WHERE attendance_id = ? LIMIT 1', (row['id'],))
        if cursor.fetchone():
            continue
        seen_by_phase = {
            'S': bool(row['seen_start']),
            'M': bool(row['seen_middle']),
            'E': bool(row['seen_end']),
        }
        present = seen_by_phase['S'] or seen_by_phase['M'] or seen_by_phase['E']

        if not present:
            status = 'absent'
            is_late = 0
            is_early_leave = 0
        else:
            # 早退：曾在某时段出现，但未参加本场「最后一次点名」对应时段
            is_early_leave = 1 if not seen_by_phase.get(last_phase, False) else 0
            if is_early_leave:
                status = 'early_leave'
                is_late = 0
            else:
                fsp = row['first_seen_phase']
                is_late = 1 if fsp and str(fsp).strip() != first_phase else 0
                # 迟到单独成状态，不与「已到」并存
                if is_late:
                    status = 'late'
                else:
                    status = 'present'

        cursor.execute('''
            UPDATE student_attendance
            SET status = ?, is_late = ?, is_early_leave = ?
            WHERE id = ?
        ''', (status, is_late, is_early_leave, row['id']))


def get_event_records_and_summary(cursor, event_id: int):
    """获取场次全员记录与汇总。"""
    cursor.execute('''
        SELECT ae.class_id, cs.course_id, cs.date
        FROM attendance_events ae
        JOIN class_sessions cs ON ae.class_session_id = cs.id
        WHERE ae.id = ?
    ''', (event_id,))
    event_meta = cursor.fetchone() or {}
    event_class_id = event_meta.get('class_id')
    event_course_id = event_meta.get('course_id')
    event_date = event_meta.get('date')

    leave_student_ids = set()
    if event_class_id and event_date:
        cursor.execute('''
            SELECT DISTINCT student_id
            FROM leave_requests
            WHERE class_id = ?
              AND (? IS NULL OR course_id = ?)
              AND leave_date = ?
              AND status = 'approved'
        ''', (event_class_id, event_course_id, event_course_id, event_date))
        leave_student_ids = {row['student_id'] for row in cursor.fetchall()}

    cursor.execute('''
        SELECT sa.id, sa.student_id, s.name, s.student_number,
               sa.status, sa.is_late, sa.is_early_leave,
               sa.seen_start, sa.seen_middle, sa.seen_end,
               sa.first_seen_phase, sa.last_seen_phase,
               sa.checkin_time, sa.confidence
        FROM student_attendance sa
        JOIN students s ON sa.student_id = s.id
        WHERE sa.event_id = ?
        ORDER BY s.student_number ASC
    ''', (event_id,))
    rows = cursor.fetchall()

    records = []
    summary = {'present': 0, 'absent': 0, 'late': 0, 'earlyLeave': 0, 'leave': 0}
    for row in rows:
        is_leave = row['student_id'] in leave_student_ids
        status = 'leave' if is_leave else row['status']

        if status == 'leave':
            summary['leave'] += 1
        elif status == 'early_leave':
            summary['earlyLeave'] += 1
        elif status == 'late':
            summary['late'] += 1
        elif status == 'present':
            summary['present'] += 1
        else:
            summary['absent'] += 1

        records.append({
            'id': row['id'],
            'studentId': row['student_id'],
            'name': row['name'],
            'studentNumber': row['student_number'],
            'status': status,
            'isLeave': is_leave,
            'isLate': bool(row['is_late']) if not is_leave else False,
            'isEarlyLeave': bool(row['is_early_leave']) if not is_leave else False,
            'seenStart': bool(row['seen_start']),
            'seenMiddle': bool(row['seen_middle']),
            'seenEnd': bool(row['seen_end']),
            'firstSeenPhase': row['first_seen_phase'],
            'lastSeenPhase': row['last_seen_phase'],
            'checkinTime': row['checkin_time'].isoformat() if row['checkin_time'] else None,
            'confidence': float(row['confidence']) if row['confidence'] else None
        })

    return records, summary


@app.route('/api/auth/login', methods=['POST'])
def login():
    """用户登录"""
    data = request.json or {}
    username = (data.get('username') or "").strip()
    password = (data.get("password") or "").strip()

    if not username or not password:
        return jsonify({'error': '用户名和密码不能为空'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        cursor.execute('SELECT id, username, role, password FROM users WHERE username = ?',
                       (username,))
        user = cursor.fetchone()

        # 兼容：允许学生直接用“学号 + 密码”登录（即使 users.username 不是学号）
        if not user:
            cursor.execute('''
                SELECT u.id, u.username, u.role, u.password
                FROM students s
                JOIN users u ON s.user_id = u.id
                WHERE s.student_number = ? AND u.role = 'student'
                LIMIT 1
            ''', (username,))
            user = cursor.fetchone()

        if user and check_password_hash(user['password'], password):
            user_id = user['id']
            username = user['username']
            role = user['role']

            # 获取用户详细信息
            if role == 'student':
                cursor.execute('''
                    SELECT s.id, s.name, s.student_number, s.class_id, c.class_name
                    FROM students s
                    LEFT JOIN classes c ON s.class_id = c.id
                    WHERE s.user_id = ?
                ''', (user_id,))
                student = cursor.fetchone()
                if student:
                    user_info = {
                        # 学生端接口以 students.id 作为主键，这里直接返回 student id
                        'id': student['id'],
                        'userId': user_id,
                        'username': username,
                        'role': role,
                        'studentId': student['student_number'],
                        'name': student['name'],
                        'classId': student['class_id'],
                        'className': student['class_name'] or ''
                    }
                else:
                    cursor.close()
                    conn.close()
                    return jsonify({
                        'error': '该账号无学生档案，请用学号联系管理员检查 students 表与 users 是否关联',
                    }), 403
            elif role == 'teacher':
                cursor.execute('SELECT t.id, t.name, t.employee_number FROM teachers t WHERE t.user_id = ?', (user_id,))
                teacher = cursor.fetchone()
                if teacher:
                    user_info = {
                        'id': user_id,
                        'username': username,
                        'role': role,
                        'teacherId': teacher['id'],
                        'name': teacher['name'],
                        'employeeNumber': teacher['employee_number']
                    }
                else:
                    cursor.close()
                    conn.close()
                    return jsonify({'error': '教师档案缺失，请联系管理员'}), 403
            else:
                user_info = {
                    'id': user_id,
                    'username': username,
                    'role': role
                }

            cursor.close()
            conn.close()
            session.clear()
            session['user'] = user_info
            return jsonify({'success': True, 'user': user_info}), 200
        else:
            cursor.close()
            conn.close()
            return jsonify({'error': '用户名或密码错误'}), 401
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/courses', methods=['GET'])
def get_courses():
    """获取课程列表"""
    teacher_id = request.args.get('teacher_id', type=int)

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        if teacher_id:
            cursor.execute('''
                SELECT c.id, c.course_name, c.course_code, c.teacher_id, t.name as teacher_name
                FROM courses c
                LEFT JOIN teachers t ON c.teacher_id = t.id
                WHERE c.teacher_id = ?
            ''', (teacher_id,))
        else:
            cursor.execute('''
                SELECT c.id, c.course_name, c.course_code, c.teacher_id, t.name as teacher_name
                FROM courses c
                LEFT JOIN teachers t ON c.teacher_id = t.id
            ''')

        courses = []
        for row in cursor.fetchall():
            courses.append({
                'id': row['id'],
                'courseName': row['course_name'],
                'courseCode': row['course_code'],
                'teacherId': row['teacher_id'],
                'teacherName': row['teacher_name']
            })

        cursor.close()
        conn.close()
        return jsonify(courses), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/courses', methods=['POST'])
def create_course():
    """创建课程"""
    data = request.json or {}
    course_name = (data.get('courseName') or '').strip()
    course_code = (data.get('courseCode') or '').strip()
    teacher_id = data.get('teacherId')

    if not course_name:
        return jsonify({'error': '课程名称不能为空'}), 400
    if not course_code:
        return jsonify({'error': '课程编号不能为空'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id FROM courses WHERE course_code = ?', (course_code,))
        if cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '课程编号已存在'}), 400

        cursor.execute('''
            INSERT INTO courses (course_name, course_code, teacher_id)
            VALUES (?, ?, ?)
        ''', (course_name, course_code, teacher_id))
        course_id = cursor.lastrowid
        conn.commit()

        cursor.execute('''
            SELECT c.id, c.course_name, c.course_code, c.teacher_id, t.name AS teacher_name
            FROM courses c
            LEFT JOIN teachers t ON c.teacher_id = t.id
            WHERE c.id = ?
        ''', (course_id,))
        row = cursor.fetchone()

        cursor.close()
        conn.close()
        return jsonify({
            'success': True,
            'course': {
                'id': row['id'],
                'courseName': row['course_name'],
                'courseCode': row['course_code'],
                'teacherId': row['teacher_id'],
                'teacherName': row['teacher_name']
            }
        }), 201
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/courses/<int:course_id>', methods=['PUT'])
def update_course(course_id):
    """更新课程"""
    data = request.json or {}
    course_name = (data.get('courseName') or '').strip()
    course_code = (data.get('courseCode') or '').strip()
    teacher_id = data.get('teacherId')

    if not course_name:
        return jsonify({'error': '课程名称不能为空'}), 400
    if not course_code:
        return jsonify({'error': '课程编号不能为空'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id FROM courses WHERE id = ?', (course_id,))
        if not cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '课程不存在'}), 404

        cursor.execute('SELECT id FROM courses WHERE course_code = ? AND id <> ?', (course_code, course_id))
        if cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '课程编号已存在'}), 400

        cursor.execute('''
            UPDATE courses
            SET course_name = ?, course_code = ?, teacher_id = ?
            WHERE id = ?
        ''', (course_name, course_code, teacher_id, course_id))
        conn.commit()

        cursor.execute('''
            SELECT c.id, c.course_name, c.course_code, c.teacher_id, t.name AS teacher_name
            FROM courses c
            LEFT JOIN teachers t ON c.teacher_id = t.id
            WHERE c.id = ?
        ''', (course_id,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()
        return jsonify({
            'success': True,
            'course': {
                'id': row['id'],
                'courseName': row['course_name'],
                'courseCode': row['course_code'],
                'teacherId': row['teacher_id'],
                'teacherName': row['teacher_name']
            }
        }), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/classes', methods=['GET'])
def get_classes():
    """获取班级列表（可按课程筛选）"""
    course_id = request.args.get('course_id', type=int)

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        query = '''
            SELECT cl.id, cl.class_name, cl.course_id, c.course_name, COUNT(s.id) AS student_count
            FROM classes cl
            LEFT JOIN courses c ON cl.course_id = c.id
            LEFT JOIN students s ON s.class_id = cl.id
            WHERE 1 = 1
        '''
        params = []
        if course_id:
            query += ' AND cl.course_id = ?'
            params.append(course_id)
        query += '''
            GROUP BY cl.id, cl.class_name, cl.course_id, c.course_name
            ORDER BY cl.id DESC
        '''

        cursor.execute(query, params)
        rows = cursor.fetchall()
        data = []
        for row in rows:
            data.append({
                'id': row['id'],
                'className': row['class_name'],
                'courseId': row['course_id'],
                'courseName': row['course_name'],
                'studentCount': int(row['student_count'] or 0)
            })

        cursor.close()
        conn.close()
        return jsonify(data), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/classes', methods=['POST'])
def create_class():
    """创建班级"""
    data = request.json or {}
    class_name = (data.get('className') or '').strip()
    course_id = data.get('courseId')

    if not class_name:
        return jsonify({'error': '班级名称不能为空'}), 400
    if not course_id:
        return jsonify({'error': '请选择所属课程'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id, course_name FROM courses WHERE id = ?', (course_id,))
        course_row = cursor.fetchone()
        if not course_row:
            cursor.close()
            conn.close()
            return jsonify({'error': '所属课程不存在'}), 400

        cursor.execute('SELECT id FROM classes WHERE class_name = ? AND course_id = ?', (class_name, course_id))
        if cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '该课程下班级名称已存在'}), 400

        cursor.execute('''
            INSERT INTO classes (class_name, course_id)
            VALUES (?, ?)
        ''', (class_name, course_id))
        class_id = cursor.lastrowid
        conn.commit()

        cursor.close()
        conn.close()
        return jsonify({
            'success': True,
            'class': {
                'id': class_id,
                'className': class_name,
                'courseId': course_id,
                'courseName': course_row['course_name'],
                'studentCount': 0
            }
        }), 201
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/classes/<int:class_id>', methods=['PUT'])
def update_class(class_id):
    """更新班级"""
    data = request.json or {}
    class_name = (data.get('className') or '').strip()
    course_id = data.get('courseId')

    if not class_name:
        return jsonify({'error': '班级名称不能为空'}), 400
    if not course_id:
        return jsonify({'error': '请选择所属课程'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id FROM classes WHERE id = ?', (class_id,))
        if not cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '班级不存在'}), 404

        cursor.execute('SELECT id, course_name FROM courses WHERE id = ?', (course_id,))
        course_row = cursor.fetchone()
        if not course_row:
            cursor.close()
            conn.close()
            return jsonify({'error': '所属课程不存在'}), 400

        cursor.execute('''
            SELECT id FROM classes
            WHERE class_name = ? AND course_id = ? AND id <> ?
        ''', (class_name, course_id, class_id))
        if cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '该课程下班级名称已存在'}), 400

        cursor.execute('''
            UPDATE classes
            SET class_name = ?, course_id = ?
            WHERE id = ?
        ''', (class_name, course_id, class_id))
        conn.commit()

        cursor.close()
        conn.close()
        return jsonify({
            'success': True,
            'class': {
                'id': class_id,
                'className': class_name,
                'courseId': course_id,
                'courseName': course_row['course_name']
            }
        }), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/courses/<int:course_id>/classes', methods=['GET'])
def get_classes_by_course(course_id):
    """获取课程下的班级列表"""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        cursor.execute('''
            SELECT cl.id, cl.class_name, COUNT(s.id) as student_count
            FROM classes cl
            LEFT JOIN students s ON s.class_id = cl.id
            WHERE cl.course_id = ?
            GROUP BY cl.id, cl.class_name
        ''', (course_id,))

        classes = []
        for row in cursor.fetchall():
            classes.append({
                'id': row['id'],
                'className': row['class_name'],
                'studentCount': row['student_count']
            })

        cursor.close()
        conn.close()
        return jsonify(classes), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/students', methods=['GET'])
def get_students():
    """获取学生列表"""
    class_id = request.args.get('class_id', type=int)
    search = request.args.get('search', '')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        query = '''
            SELECT s.id, s.name, s.student_number, s.class_id, cl.class_name
            FROM students s
            LEFT JOIN classes cl ON s.class_id = cl.id
            WHERE 1=1
        '''
        params = []

        if class_id:
            query += ' AND s.class_id = ?'
            params.append(class_id)

        if search:
            query += ' AND (s.name LIKE ? OR s.student_number LIKE ?)'
            params.extend([f'%{search}%', f'%{search}%'])

        cursor.execute(query, params)


        students = []
        for row in cursor.fetchall():
            students.append({
                'id': row['id'],
                'name': row['name'],
                'studentId': row['student_number'],
                'classId': row['class_id'],
                'className': row['class_name'] or ''
            })

        cursor.close()
        conn.close()
        return jsonify(students), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/students', methods=['POST'])
def create_student():
    """创建学生"""
    data = request.json
    name = data.get('name')
    student_number = data.get('studentNumber')
    class_id = data.get('classId')
    username = data.get('username', student_number)
    password = data.get('password') or DEMO_PASSWORD

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # 创建用户
        cursor.execute('INSERT INTO users (username, password, role) VALUES (?, ?, ?)',
                       (username, generate_password_hash(password, method='pbkdf2:sha256'), 'student'))
        user_id = cursor.lastrowid

        # 创建学生
        cursor.execute('INSERT INTO students (user_id, name, student_number, class_id) VALUES (?, ?, ?, ?)',
                       (user_id, name, student_number, class_id))
        student_id = cursor.lastrowid

        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({'success': True, 'id': student_id}), 201
    except sqlite3.IntegrityError:
        conn.rollback()
        cursor.close()
        conn.close()
        return jsonify({'error': '学号或用户名已存在'}), 400
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/students/<int:student_id>', methods=['PUT'])
def update_student(student_id):
    """更新学生（姓名/学号/班级）"""
    data = request.json or {}
    name = (data.get('name') or '').strip()
    student_number = (data.get('studentNumber') or '').strip()
    class_id = data.get('classId')

    if not name:
        return jsonify({'error': '姓名不能为空'}), 400
    if not student_number:
        return jsonify({'error': '学号不能为空'}), 400
    if not class_id:
        return jsonify({'error': '请选择班级'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('SELECT id, user_id, student_number FROM students WHERE id = ?', (student_id,))
        old_row = cursor.fetchone()
        if not old_row:
            cursor.close()
            conn.close()
            return jsonify({'error': '学生不存在'}), 404

        cursor.execute('SELECT id FROM classes WHERE id = ?', (class_id,))
        if not cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '班级不存在'}), 400

        cursor.execute('SELECT id FROM students WHERE student_number = ? AND id <> ?', (student_number, student_id))
        if cursor.fetchone():
            cursor.close()
            conn.close()
            return jsonify({'error': '学号已存在'}), 400

        old_student_number = old_row['student_number']
        user_id = old_row['user_id']
        if user_id and old_student_number != student_number:
            cursor.execute('SELECT username FROM users WHERE id = ?', (user_id,))
            user_row = cursor.fetchone()
            if user_row and user_row.get('username') == old_student_number:
                cursor.execute('SELECT id FROM users WHERE username = ? AND id <> ?', (student_number, user_id))
                if cursor.fetchone():
                    cursor.close()
                    conn.close()
                    return jsonify({'error': '新学号与已有用户名冲突，请先修改后再试'}), 400
                cursor.execute('UPDATE users SET username = ? WHERE id = ?', (student_number, user_id))

        cursor.execute('''
            UPDATE students
            SET name = ?, student_number = ?, class_id = ?
            WHERE id = ?
        ''', (name, student_number, class_id, student_id))
        conn.commit()

        cursor.close()
        conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/students/<int:student_id>', methods=['DELETE'])
def delete_student(student_id):
    """删除学生（同时删除关联用户）"""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        cursor.execute('SELECT id, user_id FROM students WHERE id = ?', (student_id,))
        student = cursor.fetchone()
        if not student:
            cursor.close()
            conn.close()
            return jsonify({'error': '学生不存在'}), 404

        user_id = student.get('user_id')
        if user_id:
            cursor.execute('DELETE FROM users WHERE id = ?', (user_id,))
        else:
            cursor.execute('DELETE FROM students WHERE id = ?', (student_id,))

        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/leave-requests', methods=['POST'])
def create_leave_request():
    """学生发起请假申请（演示阶段默认审批通过并同步课堂）。"""
    data = request.json or {}
    student_id = data.get('studentId')
    if session['user']['role'] == 'student' and student_id != session['user']['id']:
        return jsonify(error='只能提交当前账号的请假申请'), 403
    leave_date = data.get('leaveDate')
    reason = data.get('reason', '')
    course_id = data.get('courseId')
    class_id = data.get('classId')

    if not student_id or not leave_date:
        return jsonify({'error': '缺少 studentId 或 leaveDate'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        if not class_id:
            cursor.execute('SELECT class_id FROM students WHERE id = ?', (student_id,))
            row = cursor.fetchone()
            class_id = row['class_id'] if row else None
        if not class_id:
            return jsonify({'error': '无法确定班级，请传入 classId'}), 400

        cursor.execute('''
            INSERT INTO leave_requests
            (student_id, class_id, course_id, leave_date, reason, status, approved_at)
            VALUES (?, ?, ?, ?, ?, 'approved', ?)
        ''', (student_id, class_id, course_id, leave_date, reason, datetime.now()))
        req_id = cursor.lastrowid
        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({'success': True, 'id': req_id}), 201
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/leave-requests', methods=['GET'])
def get_leave_requests():
    """教师查询请假申请。"""
    class_id = request.args.get('class_id', type=int)
    course_id = request.args.get('course_id', type=int)
    leave_date = request.args.get('date')
    status = request.args.get('status', default='approved')
    limit = request.args.get('limit', default=50, type=int)
    limit = max(1, min(limit, 200))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        query = '''
            SELECT lr.id, lr.student_id, s.name, s.student_number,
                   lr.class_id, c.class_name, lr.course_id, co.course_name,
                   lr.leave_date, lr.reason, lr.status, lr.created_at, lr.approved_at
            FROM leave_requests lr
            JOIN students s ON lr.student_id = s.id
            LEFT JOIN classes c ON lr.class_id = c.id
            LEFT JOIN courses co ON lr.course_id = co.id
            WHERE 1=1
        '''
        params = []
        if session['user']['role'] == 'student':
            query += ' AND lr.student_id = ?'
            params.append(session['user']['id'])
        if class_id:
            query += ' AND lr.class_id = ?'
            params.append(class_id)
        if course_id:
            query += ' AND lr.course_id = ?'
            params.append(course_id)
        if leave_date:
            query += ' AND lr.leave_date = ?'
            params.append(leave_date)
        if status:
            query += ' AND lr.status = ?'
            params.append(status)
        query += ' ORDER BY lr.leave_date DESC, lr.id DESC LIMIT ?'
        params.append(limit)

        cursor.execute(query, params)
        rows = cursor.fetchall()
        data = []
        for row in rows:
            data.append({
                'id': row['id'],
                'studentId': row['student_id'],
                'name': row['name'],
                'studentNumber': row['student_number'],
                'classId': row['class_id'],
                'className': row['class_name'] or '',
                'courseId': row['course_id'],
                'courseName': row['course_name'] or '',
                'leaveDate': row['leave_date'].isoformat() if row['leave_date'] else None,
                'reason': row['reason'] or '',
                'status': row['status'],
                'createdAt': row['created_at'].isoformat() if row['created_at'] else None,
                'approvedAt': row['approved_at'].isoformat() if row['approved_at'] else None
            })
        cursor.close()
        conn.close()
        return jsonify(data), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/attendance/start', methods=['POST'])
def start_attendance():
    """开始考勤"""
    data = request.json
    # 兼容：前端当前传入的 classSessionId 实际上是“班级 id”
    class_id = data.get('classSessionId')
    requested_rule_id = data.get('ruleId')
    time_slot = data.get('timeSlot') or '默认'
    location = data.get('location')

    if not class_id:
        return jsonify({'error': '缺少必要参数 classSessionId（当前约定为班级id）'}), 400

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # 1) 找到班级对应课程
        cursor.execute('SELECT course_id FROM classes WHERE id = ?', (class_id,))
        row = cursor.fetchone()
        if not row or not row[0]:
            return jsonify({'error': f'班级不存在或未绑定课程：classId={class_id}'}), 400
        course_id = row[0]

        # 2) 确保 attendance_rules 至少有一个可用规则
        rule_id = None
        if requested_rule_id:
            cursor.execute('SELECT id FROM attendance_rules WHERE id = ?', (requested_rule_id,))
            if cursor.fetchone():
                rule_id = requested_rule_id

        if not rule_id:
            cursor.execute('SELECT id FROM attendance_rules ORDER BY id ASC LIMIT 1')
            existing_rule = cursor.fetchone()
            if existing_rule:
                rule_id = existing_rule[0]
            else:
                cursor.execute('''
                    INSERT INTO attendance_rules (rule_name, late_threshold_min, absent_threshold_min, teacher_id)
                    VALUES (?, ?, ?, ?)
                ''', ('默认规则', 15, 30, None))
                rule_id = cursor.lastrowid

        # 3) 创建/复用当天的 class_session
        today = datetime.now().date()
        cursor.execute('''
            SELECT id FROM class_sessions
            WHERE course_id = ? AND date = ? AND time_slot = ?
            ORDER BY id DESC LIMIT 1
        ''', (course_id, today, time_slot))
        existing_session = cursor.fetchone()
        if existing_session:
            class_session_id = existing_session[0]
        else:
            cursor.execute('''
                INSERT INTO class_sessions (course_id, date, time_slot, location)
                VALUES (?, ?, ?, ?)
            ''', (course_id, today, time_slot, location))
            class_session_id = cursor.lastrowid

        # 4) 创建 attendance_event
        cursor.execute('''
            INSERT INTO attendance_events (class_session_id, class_id, rule_id, start_time)
            VALUES (?, ?, ?, ?)
        ''', (class_session_id, class_id, rule_id, datetime.now()))

        event_id = cursor.lastrowid

        # 5) 初始化“应到名单”：本班全员先标记为缺勤
        cursor.execute('''
            SELECT id FROM students
            WHERE class_id = ?
        ''', (class_id,))
        students = cursor.fetchall()
        for row in students:
            student_id = row[0]
            cursor.execute('''
                INSERT INTO student_attendance
                (event_id, student_id, status, is_late, is_early_leave, seen_start, seen_middle, seen_end)
                VALUES (?, ?, 'absent', 0, 0, 0, 0, 0)
            ''', (event_id, student_id))

        conn.commit()
        cursor.close()
        conn.close()

        return jsonify({'success': True, 'eventId': event_id, 'classSessionId': class_session_id, 'ruleId': rule_id}), 201
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/attendance/events/<int:event_id>/records', methods=['GET'])
def get_attendance_records(event_id):
    """获取考勤记录"""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        cursor.execute('''
            SELECT sa.id, sa.student_id, s.name, s.student_number, sa.status,
                   sa.is_late, sa.is_early_leave,
                   sa.seen_start, sa.seen_middle, sa.seen_end,
                   sa.first_seen_phase, sa.last_seen_phase,
                   sa.checkin_time, sa.confidence
            FROM student_attendance sa
            JOIN students s ON sa.student_id = s.id
            WHERE sa.event_id = ?
            ORDER BY s.student_number ASC
        ''', (event_id,))

        records = []
        for row in cursor.fetchall():
            records.append({
                'id': row['id'],
                'studentId': row['student_id'],
                'name': row['name'],
                'studentNumber': row['student_number'],
                'status': row['status'],
                'isLate': bool(row['is_late']),
                'isEarlyLeave': bool(row['is_early_leave']),
                'seenStart': bool(row['seen_start']),
                'seenMiddle': bool(row['seen_middle']),
                'seenEnd': bool(row['seen_end']),
                'firstSeenPhase': row['first_seen_phase'],
                'lastSeenPhase': row['last_seen_phase'],
                'checkinTime': row['checkin_time'].isoformat() if row['checkin_time'] else None,
                'confidence': float(row['confidence']) if row['confidence'] else None
            })

        cursor.close()
        conn.close()
        return jsonify(records), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/attendance/records/<int:record_id>', methods=['PATCH'])
def update_attendance_record(record_id):
    """修改考勤记录（人工修正）"""
    data = request.json
    new_status = data.get('status')
    reason = data.get('reason', '')
    teacher_id = session['user']['teacherId']
    if new_status not in {'present', 'late', 'absent', 'early_leave'}:
        return jsonify({'error': '无效的考勤状态'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        # 获取原状态
        cursor.execute('SELECT status FROM student_attendance WHERE id = ?', (record_id,))
        old_record = cursor.fetchone()
        if not old_record:
            cursor.close()
            conn.close()
            return jsonify({'error': '记录不存在'}), 404

        previous_status = old_record['status']

        # 更新状态
        cursor.execute('UPDATE student_attendance SET status = ?, is_late = ?, is_early_leave = ? WHERE id = ?',
                       (new_status, new_status == 'late', new_status == 'early_leave', record_id))

        # 记录审计日志
        cursor.execute('''
            INSERT INTO attendance_audits
            (attendance_id, teacher_id, previous_status, new_status, reason)
            VALUES (?, ?, ?, ?, ?)
        ''', (record_id, teacher_id, previous_status, new_status, reason))

        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({'success': True}), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/attendance/events/<int:event_id>/finalize', methods=['POST'])
def finalize_attendance_event(event_id):
    """确认本节课考勤完成：封板并返回最终结果。"""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute('''
            SELECT ae.id, ae.start_time, ae.end_time,
                   cs.date, cs.time_slot, c.course_name, cl.class_name
            FROM attendance_events ae
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            JOIN courses c ON cs.course_id = c.id
            LEFT JOIN classes cl ON ae.class_id = cl.id
            WHERE ae.id = ?
        ''', (event_id,))
        event_row = cursor.fetchone()
        if not event_row:
            cursor.close()
            conn.close()
            return jsonify({'error': '考勤场次不存在'}), 404

        # 重新计算最终状态，并封板
        closed_at = event_row['end_time'] or datetime.now()
        if not event_row['end_time']:
            recompute_event_attendance(cursor, event_id)
        cursor.execute('UPDATE attendance_events SET end_time = ? WHERE id = ?', (closed_at, event_id))

        cursor.execute('''
            SELECT ac.phase
            FROM attendance_checkpoints ac
            WHERE ac.event_id = ? ORDER BY ac.check_time, ac.id
        ''', (event_id,))
        phases = [row['phase'] for row in cursor.fetchall()]

        records, summary = get_event_records_and_summary(cursor, event_id)
        conn.commit()
        cursor.close()
        conn.close()

        return jsonify({
            'success': True,
            'event': {
                'id': event_row['id'],
                'courseName': event_row['course_name'],
                'className': event_row['class_name'],
                'date': event_row['date'].isoformat() if event_row['date'] else None,
                'timeSlot': event_row['time_slot'],
                'startTime': event_row['start_time'].isoformat() if event_row['start_time'] else None,
                'endTime': closed_at.isoformat()
            },
            'summary': summary,
            'phases': phases,
            'records': records
        }), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/attendance/history', methods=['GET'])
def get_attendance_history():
    """获取历史场次列表（用于历史记录页）。"""
    course_id = request.args.get('course_id', type=int)
    class_id = request.args.get('class_id', type=int)
    limit = request.args.get('limit', default=20, type=int)
    limit = max(1, min(limit, 100))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        query = '''
            SELECT ae.id,
                   c.course_name,
                   cl.class_name,
                   cs.date,
                   cs.time_slot,
                   ae.start_time,
                   ae.end_time,
                   COUNT(sa.id) AS total_count,
                   SUM(CASE WHEN sa.status = 'present' THEN 1 ELSE 0 END) AS present_count,
                   SUM(CASE WHEN sa.status = 'absent' THEN 1 ELSE 0 END) AS absent_count,
                   SUM(CASE WHEN sa.status = 'late' THEN 1 ELSE 0 END) AS late_count,
                   SUM(CASE WHEN sa.is_early_leave = 1 THEN 1 ELSE 0 END) AS early_leave_count,
                   (
                     SELECT GROUP_CONCAT(DISTINCT ac.phase)
                     FROM attendance_checkpoints ac
                     WHERE ac.event_id = ae.id
                   ) AS phases
            FROM attendance_events ae
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            JOIN courses c ON cs.course_id = c.id
            LEFT JOIN classes cl ON ae.class_id = cl.id
            LEFT JOIN student_attendance sa ON sa.event_id = ae.id
            WHERE 1 = 1
              AND ae.end_time IS NOT NULL
        '''
        params = []
        if course_id:
            query += ' AND c.id = ?'
            params.append(course_id)
        if class_id:
            query += ' AND ae.class_id = ?'
            params.append(class_id)

        query += '''
            GROUP BY ae.id, c.course_name, cl.class_name, cs.date, cs.time_slot, ae.start_time, ae.end_time
            ORDER BY ae.end_time DESC
            LIMIT ?
        '''
        params.append(limit)

        cursor.execute(query, params)
        rows = cursor.fetchall()
        data = []
        for row in rows:
            phases = sorted(row['phases'].split(','), key='SME'.index) if row['phases'] else []
            data.append({
                'eventId': row['id'],
                'courseName': row['course_name'],
                'className': row['class_name'] or '',
                'date': row['date'].isoformat() if row['date'] else None,
                'timeSlot': row['time_slot'],
                'startTime': row['start_time'].isoformat() if row['start_time'] else None,
                'endTime': row['end_time'].isoformat() if row['end_time'] else None,
                'summary': {
                    'total': int(row['total_count'] or 0),
                    'present': int(row['present_count'] or 0),
                    'absent': int(row['absent_count'] or 0),
                    'late': int(row['late_count'] or 0),
                    'earlyLeave': int(row['early_leave_count'] or 0),
                },
                'phases': phases
            })

        cursor.close()
        conn.close()
        return jsonify(data), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/reports/dashboard', methods=['GET'])
def get_dashboard_stats():
    """获取仪表盘统计数据。今日出勤率、本周人次等指标口径见项目 docs/统计口径说明.md"""
    teacher_id = request.args.get('teacher_id', type=int)

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # 总学生数
        cursor.execute('SELECT COUNT(*) as count FROM students')
        total_students = cursor.fetchone()[0]

        # 今日出勤率：仅统计「今天已结束点名」的场次；每场 rate = (出勤+迟到)/班级人数，多场取算术平均
        today = datetime.now().date()
        cursor.execute('''
            SELECT ae.id, ae.class_id
            FROM attendance_events ae
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            WHERE DATE(cs.date) = ? AND ae.end_time IS NOT NULL
        ''', (today,))
        today_events = cursor.fetchall() or []
        session_rates = []
        for ev_id, class_id in today_events:
            if not class_id:
                continue
            cursor.execute(
                'SELECT COUNT(*) FROM students WHERE class_id = ?',
                (class_id,)
            )
            denom_row = cursor.fetchone()
            denom = int(denom_row[0] or 0) if denom_row else 0
            if denom <= 0:
                continue
            cursor.execute(
                '''
                SELECT COUNT(*) FROM student_attendance
                WHERE event_id = ? AND status IN ('present', 'late')
                ''',
                (ev_id,)
            )
            num_row = cursor.fetchone()
            num = int(num_row[0] or 0) if num_row else 0
            session_rates.append((num * 100.0) / denom)
        if session_rates:
            today_rate_pct = round(sum(session_rates) / len(session_rates), 1)
        else:
            today_rate_pct = 0.0

        # 本周（周一至周日）：早退 / 缺勤人次 —— 与同一套条件统计，仅状态不同。
        # 含义：自然周内「已结束点名」的场次（ae.end_time 非空）下，各状态记录条数；人次可重复累计。
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)

        cursor.execute(
            """
            SELECT
                SUM(CASE WHEN sa.status = 'early_leave' THEN 1 ELSE 0 END) AS early_cnt,
                SUM(CASE WHEN sa.status = 'absent' THEN 1 ELSE 0 END) AS absent_cnt
            FROM student_attendance sa
            JOIN attendance_events ae ON sa.event_id = ae.id
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            WHERE DATE(cs.date) BETWEEN ? AND ?
              AND ae.end_time IS NOT NULL
            """,
            (week_start, week_end),
        )
        row = cursor.fetchone()
        if row:
            week_early_leave = int(row[0] or 0)
            week_absent = int(row[1] or 0)
        else:
            week_early_leave = 0
            week_absent = 0

        cursor.close()
        conn.close()

        return jsonify({
            'totalStudents': total_students,
            'todayAttendanceRate': today_rate_pct,
            'weekEarlyLeaveCount': week_early_leave,
            'weekAbsentCount': week_absent,
            # 兼容旧前端字段（可选）
            'weekLateCount': week_early_leave,
            'absentWarning': week_absent
        }), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/reports/weekly-stats', methods=['GET'])
def get_weekly_stats():
    """获取本周统计数据。可选 course_id：仅统计该课程相关场次（与报表页课程筛选一致）。"""
    course_id = request.args.get('course_id', type=int)

    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        week_start = datetime.now().date() - timedelta(days=datetime.now().weekday())

        stats = []
        for i in range(5):  # 周一到周五
            date = week_start + timedelta(days=i)
            leave_course_clause = ' AND lr.course_id = ?' if course_id else ''
            session_course_clause = ' AND cs.course_id = ?' if course_id else ''
            params = [date]
            if course_id:
                params.append(course_id)
            params.append(date)
            if course_id:
                params.append(course_id)

            cursor.execute(
                '''
                SELECT
                    COUNT(DISTINCT CASE WHEN sa.status = 'present' THEN sa.student_id END) as present,
                    COUNT(DISTINCT CASE WHEN sa.status = 'late' THEN sa.student_id END) as late,
                    COUNT(DISTINCT CASE WHEN sa.status = 'absent' THEN sa.student_id END) as absent,
                    COUNT(DISTINCT CASE WHEN sa.status = 'early_leave' THEN sa.student_id END) as early_leave,
                    (
                        SELECT COUNT(DISTINCT lr.student_id)
                        FROM leave_requests lr
                        WHERE lr.leave_date = ? AND lr.status = 'approved'
                        ''' + leave_course_clause + '''
                    ) as leave_count
                FROM student_attendance sa
                JOIN attendance_events ae ON sa.event_id = ae.id
                JOIN class_sessions cs ON ae.class_session_id = cs.id
                WHERE DATE(cs.date) = ?
                ''' + session_course_clause + '''
                ''',
                tuple(params)
            )

            row = cursor.fetchone()
            stats.append({
                'date': ['周一', '周二', '周三', '周四', '周五'][i],
                'present': row[0] or 0,
                'late': row[1] or 0,
                'absent': row[2] or 0,
                'earlyLeave': row[3] or 0,
                'leave': row[4] or 0
            })

        cursor.close()
        conn.close()
        return jsonify(stats), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route("/api/reports/academic-calendar", methods=["GET"])
def get_academic_calendar():
    """返回当前使用的学期配置（来自 academic_calendar.json，便于前端展示说明）。"""
    start, end, label = get_active_semester_query_range()
    return jsonify(active_term_key='demo', terms={'demo': {'start': start.isoformat(), 'end': end.isoformat(), 'label': label}}), 200


@app.route("/api/reports/anomaly-leaders", methods=["GET"])
def get_anomaly_leaders():
    """
    按课程统计「缺勤/迟到/早退」合计次数 Top N。
    参数:
      course_id: 必填，课程 ID
      period: week（近 7 天）| semester（当前激活学期，日期见 academic_calendar.json）
      limit: 默认 5，最大 50
    返回: { items: [...], meta: { courseId, courseName, period, periodLabel, rangeStart, rangeEnd, semesterLabel } }
    """
    course_id = request.args.get("course_id", type=int)
    period = (request.args.get("period") or "week").strip().lower()
    if period not in ("week", "semester"):
        period = "week"
    limit = request.args.get("limit", default=5, type=int)
    limit = max(1, min(limit, 50))

    if not course_id:
        return jsonify({"error": "请指定 course_id"}), 400

    today = datetime.now().date()
    semester_label = ""

    if period == "semester":
        rng = get_active_semester_query_range()
        if rng is None:
            meta = {
                "courseId": course_id,
                "courseName": None,
                "period": period,
                "periodLabel": "本学期（学期尚未开始或无可用的学期配置）",
                "rangeStart": None,
                "rangeEnd": None,
                "semesterLabel": None,
            }
            return jsonify({"items": [], "meta": meta}), 200
        start_date, end_date, semester_label = rng
        period_label = f"本学期（{semester_label}）" if semester_label else "本学期"
    else:
        start_date = today - timedelta(days=6)
        end_date = today
        period_label = "近一周"

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT course_name FROM courses WHERE id = ?", (course_id,))
        crow = cursor.fetchone()
        course_name = None
        if crow:
            course_name = crow["course_name"] if isinstance(crow, dict) else crow[0]

        cursor.execute(
            """
            SELECT s.id AS student_id,
                   s.name,
                   s.student_number,
                   SUM(CASE WHEN sa.status = 'absent' THEN 1 ELSE 0 END) AS absent_count,
                   SUM(CASE WHEN sa.status = 'late' THEN 1 ELSE 0 END) AS late_count,
                   SUM(CASE WHEN sa.status = 'early_leave' THEN 1 ELSE 0 END) AS early_leave_count,
                   SUM(
                       CASE WHEN sa.status IN ('absent', 'late', 'early_leave') THEN 1 ELSE 0 END
                   ) AS anomaly_total
            FROM student_attendance sa
            JOIN students s ON sa.student_id = s.id
            JOIN attendance_events ae ON sa.event_id = ae.id
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            WHERE ae.end_time IS NOT NULL
              AND cs.course_id = ?
              AND cs.date >= ?
              AND cs.date <= ?
              AND NOT EXISTS (
                  SELECT 1 FROM leave_requests lr
                  WHERE lr.student_id = s.id AND lr.class_id = ae.class_id
                    AND (lr.course_id = cs.course_id OR lr.course_id IS NULL)
                    AND lr.leave_date = cs.date AND lr.status = 'approved'
              )
            GROUP BY s.id, s.name, s.student_number
            HAVING anomaly_total > 0
            ORDER BY anomaly_total DESC, s.student_number ASC
            LIMIT ?
            """,
            (course_id, start_date, end_date, limit),
        )
        rows = cursor.fetchall()
        items = []
        for r in rows:
            items.append(
                {
                    "studentId": r["student_id"],
                    "name": r["name"],
                    "studentNumber": r["student_number"],
                    "absentCount": int(r["absent_count"] or 0),
                    "lateCount": int(r["late_count"] or 0),
                    "earlyLeaveCount": int(r["early_leave_count"] or 0),
                    "anomalyTotal": int(r["anomaly_total"] or 0),
                }
            )
        meta = {
            "courseId": course_id,
            "courseName": course_name,
            "period": period,
            "periodLabel": period_label,
            "rangeStart": start_date.isoformat(),
            "rangeEnd": end_date.isoformat(),
            "semesterLabel": semester_label if period == "semester" else None,
        }
        cursor.close()
        conn.close()
        return jsonify({"items": items, "meta": meta}), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception("Database operation failed")
        return jsonify({"error": "操作失败，请检查本地运行日志"}), 500


@app.route('/api/reports/session-details', methods=['GET'])
def get_session_details():
    """按课程+日期获取单场次考勤明细（用于导出）"""
    course_id = request.args.get('course_id', type=int)
    date_str = request.args.get('date')  # YYYY-MM-DD
    class_id = request.args.get('class_id', type=int)
    event_id = request.args.get('event_id', type=int)

    if not event_id and (not course_id or not date_str):
        return jsonify({'error': '请提供 event_id，或提供 course_id + date'}), 400

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        target_event = None
        if event_id:
            cursor.execute('''
                SELECT ae.id, ae.class_id, ae.start_time, ae.end_time,
                       cs.date, cs.time_slot, c.id AS course_id, c.course_name
                FROM attendance_events ae
                JOIN class_sessions cs ON ae.class_session_id = cs.id
                JOIN courses c ON cs.course_id = c.id
                WHERE ae.id = ?
            ''', (event_id,))
            target_event = cursor.fetchone()
        else:
            query = '''
                SELECT ae.id, ae.class_id, ae.start_time, ae.end_time,
                       cs.date, cs.time_slot, c.id AS course_id, c.course_name
                FROM attendance_events ae
                JOIN class_sessions cs ON ae.class_session_id = cs.id
                JOIN courses c ON cs.course_id = c.id
                WHERE c.id = ? AND DATE(cs.date) = ?
            '''
            params = [course_id, date_str]
            if class_id:
                query += ' AND ae.class_id = ?'
                params.append(class_id)
            query += ' ORDER BY ae.start_time DESC, ae.id DESC LIMIT 1'
            cursor.execute(query, params)
            target_event = cursor.fetchone()

        if not target_event:
            cursor.close()
            conn.close()
            return jsonify({'error': '未找到对应考勤场次'}), 404

        target_event_id = target_event['id']

        cursor.execute('''
            SELECT phase, check_time, recognized_count, recognized_names_json
            FROM attendance_checkpoints
            WHERE event_id = ?
            ORDER BY check_time ASC, id ASC
        ''', (target_event_id,))
        checkpoints = []
        for row in cursor.fetchall():
            try:
                names = json.loads(row['recognized_names_json']) if row['recognized_names_json'] else []
            except Exception:
                names = []
            checkpoints.append({
                'phase': row['phase'],
                'checkTime': row['check_time'].isoformat() if row['check_time'] else None,
                'recognizedCount': row['recognized_count'] or 0,
                'recognizedNames': names
            })

        cursor.execute('''
            SELECT s.name, s.student_number,
                   sa.status, sa.is_late, sa.is_early_leave,
                   sa.seen_start, sa.seen_middle, sa.seen_end,
                   sa.first_seen_phase, sa.last_seen_phase,
                   sa.checkin_time, sa.confidence
            FROM student_attendance sa
            JOIN students s ON sa.student_id = s.id
            WHERE sa.event_id = ?
            ORDER BY s.student_number ASC
        ''', (target_event_id,))
        rows = cursor.fetchall()

        records = []
        present_count = 0
        late_count = 0
        absent_count = 0
        early_leave_count = 0
        for row in rows:
            st = row['status']
            if st == 'present':
                present_count += 1
            elif st == 'late':
                late_count += 1
            elif st == 'early_leave':
                early_leave_count += 1
            elif st == 'absent':
                absent_count += 1

            records.append({
                'name': row['name'],
                'studentNumber': row['student_number'],
                'status': row['status'],
                'isLate': bool(row['is_late']),
                'isEarlyLeave': bool(row['is_early_leave']),
                'seenStart': bool(row['seen_start']),
                'seenMiddle': bool(row['seen_middle']),
                'seenEnd': bool(row['seen_end']),
                'firstSeenPhase': row['first_seen_phase'],
                'lastSeenPhase': row['last_seen_phase'],
                'checkinTime': row['checkin_time'].isoformat() if row['checkin_time'] else None,
                'confidence': float(row['confidence']) if row['confidence'] else None
            })

        cursor.close()
        conn.close()

        return jsonify({
            'event': {
                'id': target_event['id'],
                'courseId': target_event['course_id'],
                'courseName': target_event['course_name'],
                'classId': target_event['class_id'],
                'date': target_event['date'].isoformat() if target_event['date'] else None,
                'timeSlot': target_event['time_slot'],
                'startTime': target_event['start_time'].isoformat() if target_event['start_time'] else None,
                'endTime': target_event['end_time'].isoformat() if target_event['end_time'] else None
            },
            'summary': {
                'present': present_count,
                'late': late_count,
                'absent': absent_count,
                'earlyLeave': early_leave_count
            },
            'checkpoints': checkpoints,
            'records': records
        }), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route('/api/student/<int:student_id>/attendance', methods=['GET'])
def get_student_attendance(student_id):
    """获取学生的考勤记录"""
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    try:
        query = '''
            SELECT sa.id,
                   CASE WHEN lr.id IS NOT NULL THEN 'leave' ELSE sa.status END AS status,
                   sa.is_late, sa.is_early_leave, sa.checkin_time, c.course_name, cs.date
            FROM student_attendance sa
            JOIN attendance_events ae ON sa.event_id = ae.id
            JOIN class_sessions cs ON ae.class_session_id = cs.id
            JOIN courses c ON cs.course_id = c.id
            LEFT JOIN leave_requests lr
              ON lr.student_id = sa.student_id
             AND lr.leave_date = cs.date
             AND lr.status = 'approved'
            WHERE sa.student_id = ?
        '''
        params = [student_id]

        if start_date:
            query += ' AND DATE(cs.date) >= ?'
            params.append(start_date)
        if end_date:
            query += ' AND DATE(cs.date) <= ?'
            params.append(end_date)

        query += ' ORDER BY cs.date DESC, sa.checkin_time DESC'

        cursor.execute(query, params)

        records = []
        for row in cursor.fetchall():
            records.append({
                'id': row['id'],
                'status': row['status'],
                'isLate': bool(row['is_late']),
                'isEarlyLeave': bool(row['is_early_leave']),
                'checkinTime': row['checkin_time'].isoformat() if row['checkin_time'] else None,
                'courseName': row['course_name'],
                'date': row['date'].isoformat() if row['date'] else None
            })

        cursor.close()
        conn.close()
        return jsonify(records), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception('Database operation failed')
        return jsonify({'error': '操作失败，请检查本地运行日志'}), 500


@app.route("/api/reports/warning-candidates", methods=["GET"])
def get_warning_candidates():
    """
    按「异常场次占比」筛选建议预警学生。
    参数:
      course_id 必填
      threshold 默认 0.2, min_sessions 默认 1
      period:
        rolling7 — 与 anomaly-leaders 的 period=week 相同（今日往前共 7 天）
        semester — 与 anomaly-leaders 的 period=semester 相同（当前激活学期）
        natural_week — 日历周一至周日
        custom — 须配合 start_date、end_date（YYYY-MM-DD）
    """
    course_id = request.args.get("course_id", type=int)
    threshold = request.args.get("threshold", default=0.2, type=float)
    min_sessions = request.args.get("min_sessions", default=1, type=int)
    period = (request.args.get("period") or "rolling7").strip().lower()
    if not course_id:
        return jsonify({"error": "请指定 course_id"}), 400
    threshold = max(0.0, min(1.0, threshold))
    min_sessions = max(0, min_sessions)

    today = datetime.now().date()

    if period == "semester":
        rng = get_active_semester_query_range()
        if rng is None:
            meta = {
                "courseId": course_id,
                "threshold": threshold,
                "minSessions": min_sessions,
                "rangeStart": None,
                "rangeEnd": None,
                "period": "semester",
                "periodLabel": "本学期（学期尚未开始或无可用的学期配置）",
            }
            return jsonify({"items": [], "meta": meta}), 200
        week_start, week_end, semester_label = rng
        period_label = f"本学期（{semester_label}）" if semester_label else "本学期"
        period = "semester"
    elif period == "natural_week":
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)
        period_label = "自然周（周一至周日）"
    elif period == "custom":
        start_raw = (request.args.get("start_date") or "").strip()
        end_raw = (request.args.get("end_date") or "").strip()
        if not start_raw or not end_raw:
            return jsonify({"error": "自定义区间请提供 start_date 与 end_date"}), 400
        try:
            week_start = datetime.strptime(start_raw[:10], "%Y-%m-%d").date()
            week_end = datetime.strptime(end_raw[:10], "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"error": "日期格式须为 YYYY-MM-DD"}), 400
        if week_start > week_end:
            return jsonify({"error": "开始日期不能晚于结束日期"}), 400
        if (week_end - week_start).days > 120:
            return jsonify({"error": "自定义区间最长 120 天"}), 400
        period_label = "自定义区间"
    else:
        # rolling7：与 anomaly-leaders 近一周一致（今日往前共 7 天）
        period = "rolling7"
        week_end = today
        week_start = today - timedelta(days=6)
        period_label = "近一周（滚动7天）"

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT
                s.id AS student_id,
                s.name,
                s.student_number,
                (
                    SELECT COUNT(DISTINCT ae.id)
                    FROM attendance_events ae
                    JOIN class_sessions cs ON ae.class_session_id = cs.id
                    JOIN student_attendance sa ON sa.event_id = ae.id AND sa.student_id = s.id
                    WHERE ae.class_id = s.class_id
                      AND cs.course_id = ?
                      AND DATE(cs.date) BETWEEN ? AND ?
                      AND ae.end_time IS NOT NULL
                ) AS expected_sessions,
                (
                    SELECT COUNT(DISTINCT ae2.id)
                    FROM attendance_events ae2
                    JOIN class_sessions cs2 ON ae2.class_session_id = cs2.id
                    INNER JOIN student_attendance sa2
                      ON sa2.event_id = ae2.id AND sa2.student_id = s.id
                    WHERE ae2.class_id = s.class_id
                      AND cs2.course_id = ?
                      AND DATE(cs2.date) BETWEEN ? AND ?
                      AND ae2.end_time IS NOT NULL
                      AND sa2.status IN ('late', 'absent', 'early_leave')
                      AND NOT EXISTS (
                          SELECT 1 FROM leave_requests lr
                          WHERE lr.student_id = s.id AND lr.class_id = ae2.class_id
                            AND (lr.course_id = cs2.course_id OR lr.course_id IS NULL)
                            AND lr.leave_date = cs2.date AND lr.status = 'approved'
                      )
                ) AS anomaly_sessions
            FROM students s
            INNER JOIN classes cl ON s.class_id = cl.id AND cl.course_id = ?
            """,
            (
                course_id,
                week_start,
                week_end,
                course_id,
                week_start,
                week_end,
                course_id,
            ),
        )
        rows = cursor.fetchall()
        items = []
        for r in rows:
            denom = int(r["expected_sessions"] or 0)
            num = int(r["anomaly_sessions"] or 0)
            if denom < min_sessions:
                continue
            ratio = (float(num) / float(denom)) if denom > 0 else 0.0
            if ratio < threshold:
                continue
            items.append(
                {
                    "studentId": int(r["student_id"]),
                    "name": r["name"],
                    "studentNumber": r["student_number"],
                    "expectedSessions": denom,
                    "anomalySessions": num,
                    "anomalyRatio": round(ratio, 4),
                    "anomalyRatioPercent": round(ratio * 100.0, 2),
                }
            )
        items.sort(key=lambda x: (-x["anomalyRatio"], x["studentNumber"] or ""))
        meta = {
            "courseId": course_id,
            "threshold": threshold,
            "minSessions": min_sessions,
            "rangeStart": week_start.isoformat(),
            "rangeEnd": week_end.isoformat(),
            "period": period,
            "periodLabel": period_label,
        }
        cursor.close()
        conn.close()
        return jsonify({"items": items, "meta": meta}), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception("Database operation failed")
        return jsonify({"error": "操作失败，请检查本地运行日志"}), 500


@app.route("/api/messages/to-students", methods=["POST"])
def post_messages_to_students():
    """教师向多名学生发送站内消息（预警正文）。"""
    data = request.get_json(silent=True) or {}
    student_ids = data.get("studentIds") or data.get("student_ids")
    title = (data.get("title") or "").strip()
    body = (data.get("body") or "").strip()
    course_id = data.get("courseId") or data.get("course_id")
    sender_user_id = session['user']['id']

    if not isinstance(student_ids, list) or not student_ids:
        return jsonify({"error": "请指定 studentIds 列表"}), 400
    if not title:
        return jsonify({"error": "标题不能为空"}), 400
    if not body:
        return jsonify({"error": "正文不能为空"}), 400
    if not sender_user_id:
        return jsonify({"error": "缺少发送者 senderUserId"}), 400

    try:
        ids_int = [int(x) for x in student_ids]
    except (TypeError, ValueError):
        return jsonify({"error": "studentIds 格式无效"}), 400
    ids_int = list(dict.fromkeys(ids_int))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, role FROM users WHERE id = ?",
            (int(sender_user_id),),
        )
        urow = cursor.fetchone()
        if not urow or urow.get("role") != "teacher":
            cursor.close()
            conn.close()
            return jsonify({"error": "仅教师账号可发送预警消息"}), 403

        cursor.execute(
            "SELECT id FROM students WHERE id IN ({})".format(
                ",".join(["?"] * len(ids_int))
            ),
            ids_int,
        )
        valid = {row["id"] for row in cursor.fetchall()}
        if not set(ids_int).issubset(valid):
            cursor.close()
            conn.close()
            return jsonify({"error": "部分学生 ID 不存在"}), 400

        course_sql_id = None
        if course_id is not None:
            try:
                course_sql_id = int(course_id)
            except (TypeError, ValueError):
                cursor.close()
                conn.close()
                return jsonify({"error": "courseId 无效"}), 400

        for sid in ids_int:
            cursor.execute(
                """
                INSERT INTO student_teacher_messages
                  (student_id, course_id, title, body, sender_user_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, course_sql_id, title[:200], body, int(sender_user_id), datetime.now()),
            )

        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({"success": True, "sent": len(ids_int)}), 200
    except Exception as e:
        conn.rollback()
        cursor.close()
        conn.close()
        app.logger.exception("Database operation failed")
        return jsonify({"error": "操作失败，请检查本地运行日志"}), 500


@app.route("/api/student/messages", methods=["GET"])
def get_student_messages():
    """学生消息中心列表（时间、标题、正文；无已读字段）。"""
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"error": "请指定 student_id"}), 400
    limit = request.args.get("limit", default=100, type=int)
    limit = max(1, min(limit, 200))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT id, title, body, created_at, course_id
            FROM student_teacher_messages
            WHERE student_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (student_id, limit),
        )
        rows = cursor.fetchall()
        items = []
        for row in rows:
            ts = row["created_at"]
            items.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "body": row["body"],
                    "createdAt": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                    "courseId": row["course_id"],
                }
            )
        cursor.close()
        conn.close()
        return jsonify({"items": items}), 200
    except Exception as e:
        cursor.close()
        conn.close()
        app.logger.exception("Database operation failed")
        return jsonify({"error": "操作失败，请检查本地运行日志"}), 500

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Run the local fictional attendance demo')
    parser.add_argument('--port', type=int, default=8765)
    options = parser.parse_args()
    initialize(app.config['DATABASE'])
    app.run(host='127.0.0.1', port=options.port)
