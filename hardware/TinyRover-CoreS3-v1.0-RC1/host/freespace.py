"""How far is it clear, per direction, from one picture.

The network gives a cautious distance for each of 20 columns. On the real car the
front range sensor measures the middle one, so every picture checks itself.
"""
import io

import numpy as np
from PIL import Image

COLUMNS, WIDTH, HEIGHT = 20, 160, 120
NEAR, FAR = .05, 3.0
CAUTION = .3            # predict the distance that 70% of cases exceed


def preprocess(jpeg):
    with Image.open(io.BytesIO(jpeg)) as im:
        if im.format != "JPEG" or im.size != (320, 240):
            raise ValueError("expected 320x240 JPEG")
        return np.asarray(im.convert("RGB").resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR))


def encode(metres):
    return np.log(np.clip(metres, NEAR, FAR)).astype(np.float32)


def build():
    from tensorflow.keras import Model, layers
    x = image = layers.Input((HEIGHT, WIDTH, 3), dtype="uint8")
    x = layers.Rescaling(1 / 127.5, -1)(x)
    # Evening pictures are very dark: judge shapes, not brightness.
    x = layers.LayerNormalization(axis=[1, 2, 3], center=False, scale=False)(x)
    for n, size in ((16, 5), (32, 3), (48, 3), (64, 3)):
        x = layers.Conv2D(n, size, strides=2, padding="same", use_bias=False)(x)
        x = layers.ReLU()(layers.BatchNormalization()(x))
    x = layers.ReLU()(layers.Conv2D(24, 1)(x))
    x = layers.Dropout(.2)(layers.Flatten()(x))
    x = layers.Dense(128, activation="relu")(x)
    return Model(image, layers.Dense(COLUMNS)(x), name="freespace")


def loss(y, p):
    import tensorflow as tf
    e = y - p
    return tf.reduce_mean(tf.maximum(CAUTION * e, (CAUTION - 1) * e))


def distances(model, pictures):
    """Metres straight ahead of the camera, per picture and column, left to right."""
    y = model(np.stack([preprocess(p) for p in pictures]), training=False).numpy()
    if not np.isfinite(y).all():
        raise ValueError("invalid distances")
    return np.exp(np.clip(y, np.log(NEAR), np.log(FAR)))
