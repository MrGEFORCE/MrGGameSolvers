import cv2
import os

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from cv import const
from storage.data_paths import EXPERIMENT_ROOT

output_dir = EXPERIMENT_ROOT / Path(__file__).parent.name / "prototype-tiles"

# =========================
# 主逻辑
# =========================
img = cv2.imread(str(const.REFERENCE_IMAGE))
img_draw = img.copy()

if const.SAVE_FLAG and not os.path.exists(output_dir):
    os.makedirs(output_dir)

count = 0

for r in range(const.rows):
    for c in range(const.cols):
        # 计算当前块左上角
        x = const.start_x + c * (const.size + const.gap_x)
        y = const.start_y + r * (const.size + const.gap_y)

        # 右下角
        x2 = x + const.size
        y2 = y + const.size

        # 画框（调试用）
        cv2.rectangle(img_draw, (x, y), (x2, y2), (0, 255, 0), 2)

        # 保存小图
        if const.SAVE_FLAG:
            crop = img[y:y2, x:x2]
            filename = f"{output_dir}/tile_{r}_{c}.png"
            cv2.imwrite(filename, crop)

        count += 1

print(f"总块数: {count}")

# =========================
# 显示结果（调试用）
# =========================
cv2.imshow("grid", img_draw)
cv2.waitKey(0)
cv2.destroyAllWindows()
