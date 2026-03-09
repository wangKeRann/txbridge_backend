import warnings
warnings.filterwarnings('ignore')
from ultralytics import YOLO

if __name__ == '__main__':
    # choose your yaml file
    model = YOLO('/data/anonym1/Users/tky_data/ultralytics-yolo11-20260203/ultralytics-yolo11-main/ultralytics/cfg/models/mymodel/yolo11m-ContextGuideFPN-CSP-PTB.yaml')
    model.info(detailed=True)
    try:
        model.profile(imgsz=[640, 640])
    except Exception as e:
        print(e)
        pass
    model.fuse()