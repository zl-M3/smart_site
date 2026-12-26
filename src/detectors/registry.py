"""Load independently configured detection modules."""
from .yolov5 import load_model, predict


class YoloV5Detector:
    def __init__(self, tag, weights, device, conf, iou, imgsz):
        self.tag = tag
        self.model, self.names = load_model(weights, [], device)
        self.conf, self.iou, self.imgsz = conf, iou, imgsz

    def detect(self, image):
        return self.tag, predict(self.model, image, self.conf, self.iou, self.imgsz), self.names


def load_detectors(config, device):
    confidence = {
        "ppe": config["conf_ppe"],
        "fire_smoke": min(config["conf_fire"], config["conf_smoke"]),
        "equipment": config.get("conf_equipment", 0.45),
    }
    detectors = {}
    status = {}
    for tag, spec in config["detectors"].items():
        if not spec["enabled"]:
            status[tag] = {"state": "disabled"}
            continue
        if tag not in confidence:
            status[tag] = {"state": "error", "detail": f"不支持的检测器类型: {tag}"}
            continue
        try:
            detector = YoloV5Detector(tag, spec["weights"], device, confidence[tag],
                                      config["iou"], config["imgsz"])
            if tag == "ppe":
                detector.conf = min([detector.conf, *config.get("class_conf", {}).get("ppe", {}).values()])
            if tag == "ppe":
                names = {str(name).lower().replace("-", "").replace("_", "").replace(" ", "")
                         for name in detector.names}
                if not {"hardhat", "nohardhat"} <= names:
                    raise ValueError("安全帽权重需要 Hardhat 和 NO-Hardhat")
            detectors[tag] = detector
            status[tag] = {"state": "ready", "classes": detector.names}
        except Exception as exc:
            status[tag] = {"state": "error", "detail": str(exc)}
    return detectors, status
