from . import numpy_helper


def load(*args, **kwargs):
    raise RuntimeError(
        "onnx.load not supported on Termux; set MACHINE_LEARNING_MAX_BATCH_SIZE__FACIAL_RECOGNITION=1"
    )


def save(*args, **kwargs):
    raise RuntimeError("onnx.save not supported on Termux")
