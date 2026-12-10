import random
import time
from picofx import ColourPlayer
from tiny_fx import TinyFX

tiny = TinyFX()
player = ColourPlayer(tiny.rgb)

try:
    player.start()

    # Starting values
    brightness = 0.6
    hue = 0.04  # Start in the warm orange-red range

    # Loop until BOOT pressed
    while not tiny.boot_pressed():
        # Smooth brightness random walk
        brightness += random.uniform(-0.04, 0.04)
        brightness = max(0.35, min(brightness, 0.95))

        # Hue drift for colour variety
        hue += random.uniform(-0.008, 0.008)
    
        # Keep hue between deep red and amber
        hue = max(0.0, min(hue, 0.12))

        saturation = 0.95
        tiny.rgb.set_hsv(hue, saturation, brightness)

        # Steady update rate
        time.sleep(0.06)

finally:
    player.stop()
    tiny.rgb.set_rgb(0, 0, 0)