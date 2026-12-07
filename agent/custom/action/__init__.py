from utils import logger

from .sanjieqiyuan import *
from .count import *
from .returnOCR import *
from .NodeSuccessNum import *
try:
    # tayin 依赖 opencv-python-headless / scikit-image，两者都没有 Android 轮子，
    # APK 里装不上；缺库时只降级「拓印」任务，不能让整个 agent 起不来。
    from .tayin import *
except ImportError:
    logger.warning("手机缺少 cv2/skimage 库，tayin 不可用（缺少 opencv/scikit-image），拓印任务将失败")
