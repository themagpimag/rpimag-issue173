from picozero import RGBLED
import random
import time

# Initialise the RGB LED on GPIO 1 (Red), 2 (Green), and 3 (Blue)
rgb = RGBLED(red=1, green=2, blue=3)

# Convert HSV values (0.0 to 1.0) to an RGB tuple (0.0 to 1.0)
def hsv_to_rgb(h, s, v): 
    if s == 0.0:
        return v, v, v
    i = int(h * 6.0)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i = i % 6
    if i == 0:
        return v, t, p
    elif i == 1:
        return q, v, p
    elif i == 2:
        return p, v, t
    elif i == 3:
        return p, q, v
    elif i == 4:
        return t, p, v
    else:
        return v, p, q

try:
    # Starting values
    brightness = 0.75
    hue = 0.04  # Start in the warm orange-red range

    while True:
        # Smooth brightness random walk (slow, rolling swells)
        brightness += random.uniform(-0.04, 0.04)
        brightness = max(0.55, min(brightness, 0.95))

        # Wider hue drift for color variety
        hue += random.uniform(-0.008, 0.008)
        
        # Keep hue between deep red and warm yellow/amber
        hue = max(0.0, min(hue, 0.12))

        saturation = 0.95

        # Convert HSV to normalised RGB (0.0 to 1.0)
        r, g, b = hsv_to_rgb(hue, saturation, brightness)

        # picozero accepts colour values as floats from 0.0 to 1.0
        rgb.color = (r, g, b)

        time.sleep(0.06)

except KeyboardInterrupt:
    # Turn off the LED cleanly on exit
    rgb.off()