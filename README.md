# Smart Attendance System · 智慧课堂考勤系统

本仓库为毕业设计的独立演示版，基于功能最完整的 `FaceAttendanceSystem-copy` 整理。界面使用「香港大学」文字和通用图标。所有演示账号、姓名、课程、地点、考勤记录和消息均为虚构数据。

## 本地启动

需要 Python 3.9 或以上、Node.js 和 pnpm。以下命令在仓库根目录执行：

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements.txt
pnpm install --frozen-lockfile --ignore-scripts
pnpm run build
python backend/app.py
```

打开 [本地登录页](http://127.0.0.1:8765/)。首页按钮可以填入教师账号 `DEMO-T001` 或学生账号 `DEMO-S002`，演示口令为 `attendance-demo`。Flask 服务监听本机回环地址，SQLite 在首次启动时生成虚构记录，默认保存在 `.local/attendance.sqlite3`。如需独立的新实例，可用 `ATTENDANCE_DB` 指向另一个数据库文件。日期从首次生成样例的当天起相对计算。

## 演示流程

1. 以教师身份登录，打开「实时考勤」，选择「数据分析导论」和「示例班 A」。
2. 点击「采集示例数据」三次，依次处理课前、课中和课末。点击「确认本节课考勤完成」，可查看出勤、迟到、早退、缺勤各一条，并导出 CSV。
3. 打开「数据报表」，查看异常排行和智能预警。预警对已确认场次计算异常比例，缺勤、迟到和早退合计达到 20% 时列为建议对象，已批准的请假不计入异常。
4. 勾选示例学生 `DEMO-S002` 并发送提醒。切换到该学生账号，在「消息中心」查看本地提醒，也可以查看个人考勤和提交示例请假。

智能预警使用原项目的阈值规则和 SQLite 统计。消息存入本地数据库，整个示例流程使用本地接口。命令 `python backend/verify_demo.py` 会在临时数据库中复验考勤结算、预警、请假排除和学生收件箱。

## 可选的本地图片识别

默认使用模拟采集。要运行保留的 Dlib 识别功能，可另外安装 `backend/requirements-face.txt`，把 Dlib 的 68 点关键点模型和人脸识别 ResNet 模型放在仓库外的模型目录，并准备有授权的注册照片。注册目录按学号分子目录，例如 `DEMO-S001/`。按下列方式启动后，教师端会显示「本地图片识别」按钮：

```sh
ATTENDANCE_MODEL_DIR=/path/to/dlib-models \
ATTENDANCE_FACE_REGISTER_DIR=/path/to/local-registered-images \
python backend/app.py
```

模型文件名为 `shape_predictor_68_face_landmarks.dat` 和 `dlib_face_recognition_resnet_model_v1.dat`。上传的单次采集图片在识别结束后随临时目录清理。这个版本的流程验证使用模拟采集。可选模式需另备模型和授权样本进行验证。
