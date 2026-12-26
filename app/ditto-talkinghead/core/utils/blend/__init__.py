import numpy as np


def blend_images_cy(mask_warped, frame_warped, frame_rgb, result):
    m = mask_warped[:, :, None]
    out = m * frame_warped + (1.0 - m) * frame_rgb.astype(np.float32)
    np.clip(out, 0.0, 255.0, out=out)
    result[:] = out.astype(np.uint8)
