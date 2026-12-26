import imageio
import os
import subprocess


class FragmentWriter:
    """Mux short, independently decodable fragments as frames arrive."""
    def __init__(self, path, audio):
        self.path, self.audio, self.proc = path, audio, None

    def __call__(self, img, fmt="rgb"):
        if self.proc is None:
            h, w = img.shape[:2]
            self.proc = subprocess.Popen([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", "25", "-i", "pipe:0",
                "-i", str(self.audio), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-ar", "48000",
                "-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ll", "-rc", "vbr",
                "-cq", "14", "-b:v", "0", "-bf", "0", "-g", "10", "-pix_fmt", "yuv420p",
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                "-flush_packets", "1", str(self.path),
            ], stdin=subprocess.PIPE)
        self.proc.stdin.write((img if fmt == "rgb" else img[..., ::-1]).tobytes())

    def close(self):
        if self.proc is None:
            raise RuntimeError("No frames produced")
        try:
            self.proc.stdin.close()
        finally:
            status = self.proc.wait()
        if status:
            raise RuntimeError(f"FFmpeg streaming encoder failed ({status})")

    def abort(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass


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

    def abort(self):
        try:
            self.writer.close()
        except Exception:
            pass
