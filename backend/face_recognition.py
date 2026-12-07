import os
import math
import cv2
import dlib
import numpy as np
import time
import logging
from PIL import Image
from typing import Tuple, Optional, List, Dict, Any

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(__file__)
MODEL_DIR = os.environ.get('ATTENDANCE_MODEL_DIR', os.path.join(BASE_DIR, 'model'))

try:
    # 先尝试加载 CNN 检测器（可能依赖 CUDA）
    try:
        cnn_face_detector = dlib.cnn_face_detection_model_v1(os.path.join(MODEL_DIR, 'mmod_human_face_detector.dat'))
    except Exception as cnn_e:
        cnn_face_detector = None
        logger.warning(f"CNN 人脸检测器加载失败，已降级为 CPU 检测模式。详情: {cnn_e}")
    detector = dlib.get_frontal_face_detector()
    predictor = dlib.shape_predictor(os.path.join(MODEL_DIR, 'shape_predictor_68_face_landmarks.dat'))
    face_reco_model = dlib.face_recognition_model_v1(os.path.join(MODEL_DIR, 'dlib_face_recognition_resnet_model_v1.dat'))
    logger.info("Dlib模型加载成功")
except Exception as e:
    logger.error(f"Dlib模型加载失败，请检查 'backend/model' 目录下是否存在以下文件：mmod_human_face_detector.dat, shape_predictor_68_face_landmarks.dat, dlib_face_recognition_resnet_model_v1.dat。错误详情: {e}")
    raise  # 重新抛出异常，让上层捕获处理


RegisterDic = {}

# ==============================
#   通用工具函数
# ==============================

def FD(path):
    """人脸检测（支持中文路径）"""
    # 使用 cv2.imdecode 来支持中文路径
    try:
        # 方法1: 使用 numpy.fromfile 读取，支持中文路径
        img_array = np.fromfile(path, dtype=np.uint8)
        openImage = cv2.imdecode(img_array, cv2.IMREAD_COLOR)

        # 如果方法1失败，尝试使用PIL读取
        if openImage is None:
            pil_image = Image.open(path)
            openImage = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    except Exception as e:
        logger.warning(f"无法读取图片文件: {path}, 错误: {e}")
        return None, [], None

    if openImage is None:
        logger.warning(f"无法读取图片文件: {path}")
        return None, [], None

    image = cv2.cvtColor(openImage, cv2.COLOR_BGR2RGB)
    # upsample=1：放大后再检测，合影/远景中小脸更易检出且关键点更稳（与底库单人特写对齐更好）
    faces = detector(image, 1)
    return image, faces, openImage

def imwrite_chinese(path, img):
    """保存图片（支持中文路径）"""
    try:
        # 获取文件扩展名
        ext = os.path.splitext(path)[1]
        # 使用 cv2.imencode 编码图片
        success, encoded_img = cv2.imencode(ext, img)
        if success:
            # 使用 numpy.tofile 写入，支持中文路径
            encoded_img.tofile(path)
            return True
        else:
            logger.warning(f"无法编码图片: {path}")
            return False
    except Exception as e:
        logger.warning(f"无法保存图片文件: {path}, 错误: {e}")
        return False

def euclidean_distance(f1, f2):
    return np.linalg.norm(np.array(f1) - np.array(f2))

def cosine_distance(f1, f2):
    f1, f2 = np.array(f1), np.array(f2)
    return 1 - np.dot(f1, f2) / (np.linalg.norm(f1) * np.linalg.norm(f2))

def manhattan_distance(f1, f2):
    return np.sum(np.abs(np.array(f1) - np.array(f2)))

def get_distance(f1, f2, mode="euclidean"):
    """根据指定算法计算距离"""
    if mode == "cosine":
        return cosine_distance(f1, f2)
    elif mode == "manhattan":
        return manhattan_distance(f1, f2)
    else:
        return euclidean_distance(f1, f2)


def distance_to_confidence(min_dist: float, threshold: float) -> float:
    """
    将特征距离映射为 [0, 1] 置信度（相对当前阈值）：
    距离越小越高；距离达到 threshold 时映射为 0（贴近阈值判定的匹配）。
    """
    if threshold <= 0:
        return 0.0
    return float(max(0.0, min(1.0, 1.0 - min_dist / threshold)))

# ==============================
#   注册照特征提取
# ==============================

def _face_area(face):
    return max(1, face.right() - face.left()) * max(1, face.bottom() - face.top())


def extract_face_descriptor_from_bytes(image_bytes: bytes) -> Optional[List[float]]:
    """
    从内存中的图像字节解码并提取第一张人脸的 128 维特征（合影时取面积最大的一张）。
    解码失败或未检测到人脸时返回 None。
    """
    if not image_bytes:
        return None
    nparr = np.frombuffer(image_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if bgr is None:
        return None
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    faces = detector(rgb, 1)
    if not faces:
        return None
    if len(faces) > 1:
        faces = [max(faces, key=_face_area)]
    shape = predictor(rgb, faces[0])
    vec = face_reco_model.compute_face_descriptor(rgb, shape)
    return [float(x) for x in vec]


def get_register_features(RegisterPath):
    """
    计算注册照人脸特征。
    同一文件夹内多张图的特征会做均值；若单张图为合影（多人脸），只取面积最大的一张脸，
    避免把多人向量混在一起导致身份特征失真（否则会出现「底库像谁都不像」或误匹配他人）。
    """
    by_person: Dict[str, List[np.ndarray]] = {}

    for dirpath, _, filenames in os.walk(RegisterPath):
        for filename in filenames:
            if filename.lower().endswith(('.jpg', '.jpeg', '.png')):
                path = os.path.join(dirpath, filename)
                person_name = os.path.basename(dirpath)
                image, faces, _ = FD(path)
                if image is None:
                    print(f"[错误] {person_name} 的照片无法读取：{filename}")
                    continue
                if len(faces) == 0:
                    print(f"[警告] {person_name} 的照片未检测到人脸：{filename}")
                    continue

                # 合影：取最大人脸，避免多人特征均值污染该身份
                if len(faces) > 1:
                    faces = [max(faces, key=_face_area)]
                    logger.warning(
                        "%s/%s 检测到多张人脸，注册时仅使用面积最大的一张（请勿用合影作为单人底库首选）",
                        person_name, filename,
                    )

                features = []
                for face in faces:
                    shape = predictor(image, face)
                    descriptor = face_reco_model.compute_face_descriptor(image, shape)
                    features.append(np.array(descriptor))

                if features:
                    desc_mean = np.mean(features, axis=0)
                    by_person.setdefault(person_name, []).append(desc_mean)

    RegisterDic.clear()
    for person_name, desc_list in by_person.items():
        if desc_list:
            RegisterDic[person_name] = np.mean(np.stack(desc_list, axis=0), axis=0)
            print(f"[注册完成] {person_name} 已加入数据库（共 {len(desc_list)} 张有效注册图）")

# ==============================
#   单张图片识别
# ==============================

def recognize_faces_in_image(
    path: str, distance_mode: str = "euclidean", threshold: float = 0.4
) -> Tuple[Optional[np.ndarray], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    识别单张图片中的所有人脸。
    返回 (标注图, 命中列表, 每张脸的排查信息)。
    命中列表每项含 name / distance / confidence（仅阈值内写入）。
    排查信息含每张脸相对底库的 top_matches，便于核对「为何不是某人」。
    """
    image, faces, openimage = FD(path)
    if image is None:
        return None, [], []

    recognized: List[Dict[str, Any]] = []
    face_rank_details: List[Dict[str, Any]] = []

    for i, face in enumerate(faces):
        try:
            shape = predictor(image, face)
            face_descriptor = face_reco_model.compute_face_descriptor(image, shape)
            face_descriptor = np.array(face_descriptor)

            min_dist, matched_name = float('inf'), "未知"
            top_matches: List[Dict[str, Any]] = []

            # 如果注册字典为空，直接标记为未知
            if not RegisterDic:
                logger.warning("注册字典为空，请先进行人脸注册")
            else:
                dist_pairs = [
                    (name, get_distance(face_descriptor, feature, mode=distance_mode))
                    for name, feature in RegisterDic.items()
                ]
                dist_pairs.sort(key=lambda x: x[1])
                top_matches = [
                    {"name": n, "distance": float(d)}
                    for n, d in dist_pairs[: min(5, len(dist_pairs))]
                ]
                if dist_pairs:
                    min_dist, matched_name = dist_pairs[0][1], dist_pairs[0][0]

            face_rank_details.append({
                "face_index": i,
                "distance_mode": distance_mode,
                "threshold": float(threshold),
                "passed_threshold": bool(
                    math.isfinite(min_dist) and min_dist < threshold and matched_name != "未知"
                ),
                "best_match": {
                    "name": matched_name,
                    "distance": float(min_dist) if math.isfinite(min_dist) else None,
                },
                "top_matches": top_matches,
            })

            # 判断匹配结果
            if min_dist < threshold and matched_name != "未知":
                conf = distance_to_confidence(min_dist, threshold)
                recognized.append({
                    "name": matched_name,
                    "distance": float(min_dist),
                    "confidence": conf,
                })
                color, label = (0, 255, 0), f"{matched_name} ({min_dist:.3f})"
            else:
                color, label = (0, 0, 255), f"未知 ({min_dist:.3f})"

            # 绘制人脸框和标签
            cv2.rectangle(openimage, (face.left(), face.top()), (face.right(), face.bottom()), color, 2)
            cv2.putText(openimage, label, (face.left(), face.top() - 10),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)

        except Exception as e:
            logger.error(f"识别人脸 {i} 失败: {e}")
            continue

    logger.info(f"图片 {os.path.basename(path)} 识别完成：检测到{len(faces)}张脸，识别出{len(recognized)}人")
    return openimage, recognized, face_rank_details
