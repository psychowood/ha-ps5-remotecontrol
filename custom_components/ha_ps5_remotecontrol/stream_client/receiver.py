"""Video receiver using PyAV (`av`) and Pillow for low-FPS JPEG output."""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import av

from .const import FFMPEG_PADDING

if TYPE_CHECKING:
    from .session import Session

_LOGGER = logging.getLogger(__name__)


class AVReceiver:
    """Base AVReceiver decoding H.264/HEVC frames via PyAV."""

    def __init__(self) -> None:
        self._session: Session | None = None
        self._video_format = "rgb24"
        self._video_decoder: av.CodecContext | None = None
        self._audio_config: dict = {}

    def _set_session(self, session: Session) -> None:
        self._session = session

    def _get_audio_codec(self, header: bytes) -> None:
        """Ignore audio headers for video-only control."""
        return

    def handle_audio_data(self, buf: bytes) -> None:
        """Skip audio decoding to minimize CPU usage."""
        return

    @staticmethod
    def video_codec(codec_name: str) -> av.CodecContext:
        """Return PyAV Video CodecContext."""
        codec_ctx = av.codec.Codec(codec_name, "r").create()
        codec_ctx.pix_fmt = "yuv420p"
        codec_ctx.thread_type = av.codec.context.ThreadType.AUTO
        return codec_ctx

    @staticmethod
    def video_frame(
        buf: bytes, codec_ctx: av.CodecContext, video_format: str = "rgb24"
    ) -> av.VideoFrame | None:
        """Decode H.264/HEVC NAL unit buffer into a VideoFrame."""
        packet = av.packet.Packet(b"".join([buf, bytes(FFMPEG_PADDING)]))
        try:
            frames = codec_ctx.decode(packet)
        except av.error.InvalidDataError as error:
            _LOGGER.debug("Error decoding video frame: %s", error)
            return None
        if not frames:
            return None
        frame = frames[0]
        if frame.is_corrupt:
            _LOGGER.debug("Skipping corrupt video frame")
            return None
        if frame.format.name != video_format:
            frame = frame.reformat(frame.width, frame.height, video_format)
        return frame

    def _get_video_codec(self) -> None:
        assert self._session is not None
        self._video_decoder = AVReceiver.video_codec(self._session.codec)
        try:
            self._video_decoder.open()
        except av.error.ValueError as error:
            if self._session:
                self._session.error = str(error)
                self._session.stop()

    def handle_video_data(self, buf: bytes) -> None:
        """Decode raw video packet and pass to handle_video."""
        if not self._video_decoder:
            return
        frame = AVReceiver.video_frame(buf, self._video_decoder, self._video_format)
        if frame is not None:
            self.handle_video(frame)

    def handle_video(self, frame: av.VideoFrame) -> None:
        """Handle decoded video frame."""
        raise NotImplementedError

    def close(self) -> None:
        """Release PyAV decoder resources."""
        if self._video_decoder is not None:
            try:
                self._video_decoder.close()
            except Exception:  # pylint: disable=broad-except
                pass
            self._video_decoder = None

    @property
    def video_format(self) -> str:
        return self._video_format


class ThrottledJpegReceiver(AVReceiver):
    """AVReceiver that encodes decoded video frames to JPEG at a capped FPS."""

    def __init__(
        self,
        on_jpeg: Callable[[bytes], None],
        *,
        target_fps: float = 3.0,
        jpeg_quality: int = 80,
    ) -> None:
        super().__init__()
        self._on_jpeg = on_jpeg
        self._min_interval = 1.0 / max(0.5, float(target_fps))
        self._jpeg_quality = jpeg_quality
        self._last_encoded = 0.0

    def handle_video_data(self, buf: bytes) -> None:
        """Decode H.264/HEVC to keep decoder state valid, but skip RGB reformat when throttled."""
        if not self._video_decoder:
            return
        now = time.monotonic()
        should_emit = (now - self._last_encoded) >= self._min_interval
        packet = av.packet.Packet(b"".join([buf, bytes(FFMPEG_PADDING)]))
        try:
            frames = self._video_decoder.decode(packet)
        except av.error.InvalidDataError as error:
            _LOGGER.debug("Error decoding video frame: %s", error)
            return
        if not frames or not should_emit:
            return
        frame = frames[0]
        if frame.is_corrupt:
            return
        self._last_encoded = now
        if frame.format.name != self._video_format:
            frame = frame.reformat(frame.width, frame.height, self._video_format)
        self.handle_video(frame)

    def handle_video(self, frame: av.VideoFrame) -> None:
        """Encode frame to JPEG bytes and invoke callback."""
        buf = io.BytesIO()
        frame.to_image().save(buf, format="JPEG", quality=self._jpeg_quality)
        self._on_jpeg(buf.getvalue())
