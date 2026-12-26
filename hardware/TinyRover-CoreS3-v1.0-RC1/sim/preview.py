"""Contact sheet of simulated views with the teacher's label."""
import io, sys
import numpy as np
from PIL import Image, ImageDraw
from world import Room, teacher
sheet = Image.new("RGB", (4 * 320, 3 * 240))
for n in range(12):
    room = Room(n)
    t = dict(front=[room.range_mm(room.pose, False, 4000), 0], rear=[room.range_mm(room.pose, True, 2000), 0])
    im = Image.open(io.BytesIO(room.picture(room.pose)))
    ImageDraw.Draw(im).text((8, 8), f"{teacher(room, room.pose, t)} front {t['front'][0]}", fill=(255, 0, 0))
    sheet.paste(im, (n % 4 * 320, n // 4 * 240))
sheet.save(sys.argv[1])
