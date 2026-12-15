# 智慧课堂考勤系统

**[查看作品介绍](docs/portfolio.pdf)**

[![智慧课堂考勤系统作品集封面，点击查看 PDF](docs/figures/portfolio-cover.png)](docs/portfolio.pdf)

高校课堂常用人工点名或纸质签到。人工点名会占用上课时间，纸质签到容易出现漏签和代签，分散的考勤记录也不便按课程汇总。

本系统把课堂照片识别、考勤判定和出勤统计接到一起。老师选定课程和班级后，可在课前、课中、课末按需采集。系统按应到名单记录每轮结果，区分出勤、迟到、早退和缺勤。老师确认后可以查历史、导出场次记录，也能根据报表跟进异常。学生登录后能查看自己的考勤和提醒。

## 演示一堂课

教师选「数据分析导论」和「示例班 A」，依次采集课前、课中、课末。三轮分别采到 2、3、2 人，确认后四种出勤状态各一人。教师可以到「数据报表」给 `DEMO-S002` 发提醒，再切换到该学生账号查看考勤和消息。

## 项目文档

- [产品需求文档](docs/产品需求文档.md) · 角色、考勤规则和验收标准
- [系统设计与验收](docs/系统设计与验收.md) · 架构、考勤流程和验证结果
- [人脸识别](docs/人脸识别.md) · 照片识别和考勤写入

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
