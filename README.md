# 智慧课堂考勤系统

## 为什么做

一次点名只能知道当时谁在场。老师想区分迟到和早退、回看一段时间的出勤情况，学生也需要能自己查到结果。

## 做了什么

老师按需在课前、课中、课末采集，复核后确认本堂课的考勤。确认的记录可以查询和导出，也能用来统计异常并发送提醒。学生登录后能查自己的考勤和消息。

快速了解项目，先看下面的三步演示，再看验收样例。想了解规则和范围，可以读产品需求文档。

[验收样例](docs/系统设计与验收.md#验收记录) · [产品需求文档](docs/产品需求文档.md) · [回归脚本](backend/verify_demo.py)

## 怎么用

### 三步演示

1. 用教师示例账号进入「实时考勤」，选择「数据分析导论」和「示例班 A」。按课前、课中、课末各采集一次，确认后可看到出勤、迟到、早退和缺勤各一人。
2. 打开「数据报表」，查看异常比例，勾选 `DEMO-S002` 并发送提醒。
3. 换用学生示例账号，在「我的考勤」看结果，在「消息中心」查收提醒。

### 本地运行

需要 Python 3.9 或以上、Node.js 和 pnpm。在仓库根目录运行以下命令。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements.txt
pnpm install --frozen-lockfile --ignore-scripts
pnpm run build
python backend/app.py
```

打开 [本地登录页](http://127.0.0.1:8765/)。页面可一键填入教师账号 `DEMO-T001` 或学生账号 `DEMO-S002`，示例口令为 `attendance-demo`。

演示使用虚构班级和样例采集。可运行 `python backend/verify_demo.py` 复验结算、异常预警与提醒查收。

<details>
<summary>本地数据与可选图片识别</summary>

示例记录保存在 `.local/attendance.sqlite3`。设置 `ATTENDANCE_DB` 可指定另一个数据库文件，首次启动时会按当日日期生成独立样例。

要启用本地图片识别，可安装 `backend/requirements-face.txt`。将 Dlib 模型 `shape_predictor_68_face_landmarks.dat` 和 `dlib_face_recognition_resnet_model_v1.dat` 放在仓库外，并按学号子目录准备获授权的注册图片。

```sh
ATTENDANCE_MODEL_DIR=/path/to/dlib-models \
ATTENDANCE_FACE_REGISTER_DIR=/path/to/local-registered-images \
python backend/app.py
```

启动后，教师端会显示「本地图片识别」。演示流程用样例验证，图片识别效果需要另外测试。

</details>
