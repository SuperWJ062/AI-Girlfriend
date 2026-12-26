import cv2
import numpy as np
from ..utils.blend import blend_images_cy
from ..utils.get_mask import get_mask


class PutBackNumpy:
    def __init__(
        self,
        mask_template_path=None,
    ):
        if mask_template_path is None:
            mask = get_mask(512, 512, 0.9, 0.9)
            self.mask_ori_float = np.concatenate([mask] * 3, 2)
        else:
            mask = cv2.imread(mask_template_path, cv2.IMREAD_COLOR)
            self.mask_ori_float = mask.astype(np.float32) / 255.0

    def __call__(self, frame_rgb, render_image, M_c2o):
        h, w = frame_rgb.shape[:2]
        mask_warped = cv2.warpAffine(
            self.mask_ori_float, M_c2o[:2, :], dsize=(w, h), flags=cv2.INTER_LINEAR
        ).clip(0, 1)
        frame_warped = cv2.warpAffine(
            render_image, M_c2o[:2, :], dsize=(w, h), flags=cv2.INTER_LINEAR
        )
        result = mask_warped * frame_warped + (1 - mask_warped) * frame_rgb
        result = np.clip(result, 0, 255)
        result = result.astype(np.uint8)
        return result
    

class PutBack:
    def __init__(
        self,
        mask_template_path=None,
    ):
        if mask_template_path is None:
            mask = get_mask(512, 512, 0.9, 0.9)
            mask = np.concatenate([mask] * 3, 2)
        else:
            mask = cv2.imread(mask_template_path, cv2.IMREAD_COLOR).astype(np.float32) / 255.0

        self.mask_ori_float = np.ascontiguousarray(mask)[:,:,0]
        self.result_buffer = None

    def __call__(self, frame_rgb, render_image, M_c2o):
        h, w = frame_rgb.shape[:2]
        # 只在 512x512 投影到的局部 ROI 内做 warpAffine 和融合，避免整张 1080p 画布逐帧拷贝
        corners = np.array([[0, 0, 1], [512, 0, 1], [0, 512, 1], [512, 512, 1]], dtype=np.float32)
        mapped = (M_c2o[:2, :] @ corners.T).T
        x1 = max(0, int(np.floor(mapped[:, 0].min())) - 2)
        y1 = max(0, int(np.floor(mapped[:, 1].min())) - 2)
        x2 = min(w, int(np.ceil(mapped[:, 0].max())) + 2)
        y2 = min(h, int(np.ceil(mapped[:, 1].max())) + 2)
        rw, rh = x2 - x1, y2 - y1
        if rw <= 0 or rh <= 0:
            return frame_rgb

        M_roi = M_c2o[:2, :].copy()
        M_roi[0, 2] -= x1
        M_roi[1, 2] -= y1

        mask_warped = cv2.warpAffine(
            self.mask_ori_float, M_roi, dsize=(rw, rh), flags=cv2.INTER_LINEAR
        ).clip(0, 1)
        frame_warped = cv2.warpAffine(
            render_image, M_roi, dsize=(rw, rh), flags=cv2.INTER_LINEAR
        )
        result = frame_rgb.copy()
        roi_out = np.empty((rh, rw, 3), dtype=np.uint8)
        blend_images_cy(mask_warped, frame_warped, result[y1:y2, x1:x2], roi_out)
        result[y1:y2, x1:x2] = roi_out
        return result