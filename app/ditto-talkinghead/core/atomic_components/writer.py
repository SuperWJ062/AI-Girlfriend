import imageio
import os


class VideoWriterByImageIO:
    def __init__(self, video_path, fps=25, **kwargs):
        video_format = kwargs.get("format", "mp4")
        pixelformat = kwargs.get("pixelformat", "yuv420p")
        macro_block_size = kwargs.get("macro_block_size", 2)
        os.makedirs(os.path.dirname(video_path), exist_ok=True)
        # 优先使用 RTX GPU 的 h264_nvenc 高画质 VBR 硬件编码，失败则回退 libx264
        try:
            writer = imageio.get_writer(
                video_path,
                fps=fps,
                format=video_format,
                codec="h264_nvenc",
                ffmpeg_params=[
                    "-preset", "p4",
                    "-rc", "vbr",
                    "-cq", str(kwargs.get("crf", 14)),
                    "-b:v", "0",
                ],
                pixelformat=pixelformat,
                macro_block_size=macro_block_size,
            )
        except Exception:
            writer = imageio.get_writer(
                video_path,
                fps=fps,
                format=video_format,
                codec="libx264",
                ffmpeg_params=["-preset", "veryfast", "-crf", str(kwargs.get("crf", 15))],
                pixelformat=pixelformat,
                macro_block_size=macro_block_size,
            )
        self.writer = writer

    def __call__(self, img, fmt="bgr"):
        if fmt == "bgr":
            frame = img[..., ::-1]
        else:
            frame = img
        self.writer.append_data(frame)

    def close(self):
        self.writer.close()
