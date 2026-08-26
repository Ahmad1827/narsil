import subprocess
import tempfile
from pathlib import Path
from typing import List
from src.models import VideoClip

class VideoEngine:
    @staticmethod
    def export_timeline(clips: List[VideoClip], output_path: str):
        temp_dir = Path(tempfile.mkdtemp())
        trimmed_files = []

        try:
            for idx, clip in enumerate(clips):
                start_sec = clip.start_ms / 1000.0
                duration_sec = (clip.end_ms - clip.start_ms) / 1000.0
                temp_segment = temp_dir / f"seg_{idx}.mp4"

                cut_cmd = [
                    "ffmpeg", "-y",
                    "-ss", str(start_sec),
                    "-i", clip.path,
                    "-t", str(duration_sec),
                    "-c:v", "libx264",
                    "-c:a", "aac",
                    "-avoid_negative_ts", "make_zero",
                    str(temp_segment)
                ]
                subprocess.run(cut_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                trimmed_files.append(temp_segment)

            concat_list = temp_dir / "list.txt"
            with open(concat_list, "w", encoding="utf-8") as f:
                for tf in trimmed_files:
                    f.write(f"file '{tf.resolve().as_posix()}'\n")

            merge_cmd = [
                "ffmpeg", "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_list),
                "-c", "copy",
                output_path
            ]
            subprocess.run(merge_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        finally:
            for tf in trimmed_files:
                if tf.exists():
                    tf.unlink()
            concat_list_file = temp_dir / "list.txt"
            if concat_list_file.exists():
                concat_list_file.unlink()
            temp_dir.rmdir()
