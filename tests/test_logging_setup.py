import logging
from logging.handlers import RotatingFileHandler

from meetingops_agent.logging_setup import configure_logging


def test_configure_logging_adds_stream_handler_and_sets_level():
    configure_logging(level="DEBUG", log_file=None)
    root = logging.getLogger()
    assert root.level == logging.DEBUG
    assert any(isinstance(h, logging.StreamHandler) for h in root.handlers)


def test_configure_logging_adds_rotating_file_handler(tmp_path):
    log_path = tmp_path / "logs" / "app.log"
    configure_logging(level="INFO", log_file=str(log_path))
    root = logging.getLogger()
    file_handlers = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    assert len(file_handlers) == 1
    logging.getLogger("x").info("hello")
    for h in root.handlers:
        h.flush()
    assert log_path.exists()


def test_configure_logging_is_idempotent(tmp_path):
    configure_logging(level="INFO", log_file=str(tmp_path / "a.log"))
    configure_logging(level="INFO", log_file=str(tmp_path / "a.log"))
    root = logging.getLogger()
    # No duplicate handler accumulation across repeated calls.
    assert len([h for h in root.handlers if isinstance(h, RotatingFileHandler)]) == 1
