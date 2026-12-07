"""Verify the fictional workflow through Flask and a fresh SQLite database."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import app, initialize
from database import DEMO_PASSWORD


class DemoWorkflowTest(unittest.TestCase):
    def test_attendance_analysis_and_student_inbox(self):
        with TemporaryDirectory() as directory:
            app.config.update(TESTING=True, DATABASE=Path(directory) / 'demo.sqlite3')
            initialize(app.config['DATABASE'])
            teacher = app.test_client()
            student = app.test_client()
            self.assertEqual(teacher.get('/api/attendance/history').status_code, 401)
            login = teacher.post('/api/auth/login', json={'username': 'DEMO-T001', 'password': DEMO_PASSWORD})
            self.assertEqual(login.status_code, 200)
            report = '/api/reports/warning-candidates?course_id=1&period=rolling7'
            baseline = {row['studentNumber']: row for row in teacher.get(report).json['items']}
            self.assertEqual(baseline['DEMO-S002']['anomalyRatio'], 0.5)
            self.assertEqual(baseline['DEMO-S004']['anomalySessions'], 1)

            started = teacher.post('/api/attendance/start', json={'classSessionId': 1})
            self.assertEqual(started.status_code, 201)
            event = started.json['eventId']
            path = f'/api/attendance/events/{event}'
            for phase, count in zip('SME', (2, 3, 2)):
                capture = teacher.post('/api/attendance/recognize', json={'eventId': event, 'phase': phase, 'sample': True})
                self.assertEqual(capture.status_code, 200)
                self.assertEqual(capture.json['recognizedCount'], count)
            self.assertEqual(teacher.get(report).json['items'][0]['expectedSessions'], 4)

            finalized = teacher.post(f'{path}/finalize')
            self.assertEqual(finalized.json['phases'], ['S', 'M', 'E'])
            self.assertEqual(finalized.json['summary'], dict(present=1, late=1, earlyLeave=1, absent=1, leave=0))
            self.assertEqual(teacher.get('/api/attendance/history').json[0]['eventId'], event)
            self.assertEqual(teacher.get(f'/api/reports/session-details?event_id={event}').status_code, 200)
            high_threshold = teacher.get(report + '&threshold=0.5').json['items']
            self.assertEqual([(item['studentNumber'], item['anomalyRatio']) for item in high_threshold], [('DEMO-S002', 0.6)])

            message = teacher.post('/api/messages/to-students', json={
                'studentIds': [high_threshold[0]['studentId']],
                'courseId': 1,
                'title': '示例预警',
                'body': '请查看本周考勤',
            })
            self.assertEqual(message.json['sent'], 1)
            login = student.post('/api/auth/login', json={'username': 'DEMO-S002', 'password': DEMO_PASSWORD})
            self.assertEqual(login.status_code, 200)
            student_id = login.json['user']['id']
            records = student.get(f'/api/student/{student_id}/attendance').json
            self.assertTrue(any(record['status'] == 'late' for record in records))
            inbox = student.get(f'/api/student/messages?student_id={student_id}')
            self.assertEqual(inbox.json['items'][0]['title'], '示例预警')
            self.assertEqual(student.get('/api/leave-requests').json, [])
            self.assertEqual(student.get('/api/courses').status_code, 200)
            self.assertEqual(student.get('/api/students').status_code, 403)


if __name__ == '__main__':
    unittest.main()
