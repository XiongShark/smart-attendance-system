# 智慧课堂考勤系统

一次点名只能知道当时谁在场。这个系统支持在课前、课中、课末分次采集，区分出勤、迟到、早退和缺勤。老师确认后可以回查、导出记录，也能按课程查看异常并发送提醒。学生登录后能查自己的结果和消息。

## 一堂课的演示

- **采集。** 教师选「数据分析导论」和「示例班 A」。按三个时段各采集一次，分别采到 2、3、2 人。确认后，四种考勤状态各一人。
- **跟进。** 打开「数据报表」，选中 `DEMO-S002` 并发送提醒。样例中，该生近一周有 5 场已确认记录，其中 3 场异常。
- **自查。** 换用该学生的账号，在「我的考勤」查看结果，在「消息中心」查收提醒。

想了解具体规则，可以看 [产品需求文档](docs/产品需求文档.md)。想看演示验收结果，可以直接看 [验收样例](docs/系统设计与验收.md#验收记录)。

## 本地运行

准备 Python 3.9 或以上、Node.js 和 pnpm。在仓库根目录执行以下命令。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements.txt
pnpm install --frozen-lockfile --ignore-scripts
pnpm run build
python backend/app.py
```

打开 [本地登录页](http://127.0.0.1:8765/)，一键填入教师账号 `DEMO-T001` 或学生账号 `DEMO-S002`。演示口令为 `attendance-demo`。示例班级和采集结果均为虚构数据。

安装后也可运行 `python backend/verify_demo.py` 检查考勤结算、异常预警和学生收件箱。

<details>
<summary>样例数据库与本地图片识别</summary>

示例记录保存在 `.local/attendance.sqlite3`。设置 `ATTENDANCE_DB` 可以另建独立的样例数据库。

要启用本地图片识别，先安装 `backend/requirements-face.txt`。将 `shape_predictor_68_face_landmarks.dat` 和 `dlib_face_recognition_resnet_model_v1.dat` 放在仓库外的模型目录，注册照片须获授权，并按学号分目录存放。

```sh
ATTENDANCE_MODEL_DIR=/path/to/dlib-models \
ATTENDANCE_FACE_REGISTER_DIR=/path/to/local-registered-images \
python backend/app.py
```

启动后，教师端会显示「本地图片识别」。真实图片的识别效果待单独测试。

</details>
