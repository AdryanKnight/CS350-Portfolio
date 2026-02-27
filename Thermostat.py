#!/usr/bin/env python3
"""
CS 350 Final Project - Thermostat.py
Author: Adryan Knight

Implements a simple thermostat state machine with:
- AHT20 temperature sensor via I2C
- 16x2 LCD display (I2C backpack)
- 2 status LEDs (PWM fade/solid) for heating/cooling
- 3 buttons:
    1) MODE button: cycles OFF -> HEAT -> COOL -> OFF
    2) UP button: increases set point by 1°F
    3) DOWN button: decreases set point by 1°F
- UART output every 30 seconds: state,current_temp,set_point (comma-delimited)

NOTE:
This script is designed for a Raspberry Pi 4B running Python 3.
It uses try/except fallbacks so the file can still be imported on non-Pi systems.
You may need to adjust GPIO pin numbers to match YOUR breadboard wiring.
"""

import time
from datetime import datetime

# ---------------------------
# Configuration (EDIT ME)
# ---------------------------
DEFAULT_SETPOINT_F = 72

# GPIO pin numbers (BCM numbering) - UPDATE to match your circuit
PIN_LED_HEAT = 17      # Red LED (PWM)
PIN_LED_COOL = 27      # Blue LED (PWM)

PIN_BTN_MODE = 5       # Toggle OFF/HEAT/COOL
PIN_BTN_UP = 25        # Increase setpoint
PIN_BTN_DOWN = 12      # Decrease setpoint

# UART settings
UART_PORT = "/dev/serial0"
UART_BAUD = 115200
UART_INTERVAL_SEC = 30

# LCD settings (I2C LCD backpacks vary; typical address is 0x27 or 0x3F)
LCD_I2C_ADDRESS_CANDIDATES = [0x27, 0x3F]
LCD_COLS = 16
LCD_ROWS = 2

# Display alternates line 2 between (temp) and (state + setpoint)
DISPLAY_TOGGLE_SEC = 3.0


# ---------------------------
# Hardware Abstractions
# ---------------------------
class NullDevice:
    def on(self): pass
    def off(self): pass
    def pulse(self, *args, **kwargs): pass
    def write_string(self, *args, **kwargs): pass
    def clear(self): pass


def c_to_f(c: float) -> float:
    return (c * 9.0 / 5.0) + 32.0


# GPIOZero devices
try:
    from gpiozero import PWMLED, Button
except Exception:  # pragma: no cover
    PWMLED = None
    Button = None


# AHT20 via Adafruit CircuitPython
try:
    import board
    import busio
    import adafruit_ahtx0
except Exception:  # pragma: no cover
    board = None
    busio = None
    adafruit_ahtx0 = None


# LCD via RPLCD (common in CS350) - fallback friendly
try:
    from RPLCD.i2c import CharLCD
except Exception:  # pragma: no cover
    CharLCD = None


# UART via pyserial
try:
    import serial
except Exception:  # pragma: no cover
    serial = None


# ---------------------------
# State Machine
# ---------------------------
STATE_OFF = "off"
STATE_HEAT = "heat"
STATE_COOL = "cool"


class Thermostat:
    def __init__(self):
        self.state = STATE_OFF
        self.setpoint_f = DEFAULT_SETPOINT_F

        # LEDs
        if PWMLED is not None:
            self.led_heat = PWMLED(PIN_LED_HEAT)
            self.led_cool = PWMLED(PIN_LED_COOL)
        else:
            self.led_heat = NullDevice()
            self.led_cool = NullDevice()

        # Buttons (GPIO interrupts via callbacks)
        if Button is not None:
            self.btn_mode = Button(PIN_BTN_MODE, pull_up=True, bounce_time=0.05)
            self.btn_up = Button(PIN_BTN_UP, pull_up=True, bounce_time=0.05)
            self.btn_down = Button(PIN_BTN_DOWN, pull_up=True, bounce_time=0.05)

            self.btn_mode.when_pressed = self.on_mode_pressed
            self.btn_up.when_pressed = self.on_up_pressed
            self.btn_down.when_pressed = self.on_down_pressed
        else:
            self.btn_mode = None
            self.btn_up = None
            self.btn_down = None

        # I2C sensor
        self.sensor = None
        if busio is not None and board is not None and adafruit_ahtx0 is not None:
            try:
                i2c = busio.I2C(board.SCL, board.SDA)
                self.sensor = adafruit_ahtx0.AHTx0(i2c)
            except Exception:
                self.sensor = None

        # LCD
        self.lcd = None
        if CharLCD is not None and busio is not None and board is not None:
            # Try common I2C LCD addresses
            for addr in LCD_I2C_ADDRESS_CANDIDATES:
                try:
                    self.lcd = CharLCD("PCF8574", addr, port=1, cols=LCD_COLS, rows=LCD_ROWS)
                    self.lcd.clear()
                    break
                except Exception:
                    self.lcd = None

        if self.lcd is None:
            self.lcd = NullDevice()

        # UART
        self.uart = None
        if serial is not None:
            try:
                self.uart = serial.Serial(UART_PORT, UART_BAUD, timeout=1)
            except Exception:
                self.uart = None

        # Internal timers
        self._last_uart = 0.0
        self._last_display_toggle = 0.0
        self._display_mode = 0  # 0=temp line, 1=state/setpoint line

    # -------- Button handlers --------
    def on_mode_pressed(self):
        # Cycle OFF -> HEAT -> COOL -> OFF
        if self.state == STATE_OFF:
            self.state = STATE_HEAT
        elif self.state == STATE_HEAT:
            self.state = STATE_COOL
        else:
            self.state = STATE_OFF

    def on_up_pressed(self):
        self.setpoint_f += 1

    def on_down_pressed(self):
        self.setpoint_f -= 1

    # -------- Sensor read --------
    def read_temp_f(self) -> float:
        """
        Returns temperature in Fahrenheit.
        If sensor is unavailable, returns a fixed demo value.
        """
        if self.sensor is None:
            return 72.0  # fallback for testing without sensor
        try:
            return c_to_f(float(self.sensor.temperature))
        except Exception:
            return 72.0

    # -------- LED logic --------
    def update_leds(self, current_f: float):
        # default off
        self.led_heat.off()
        self.led_cool.off()

        # OFF state: both off
        if self.state == STATE_OFF:
            return

        # HEAT state
        if self.state == STATE_HEAT:
            if current_f < self.setpoint_f:
                # below setpoint -> heat ON -> red fades
                self.led_heat.pulse(fade_in_time=1.0, fade_out_time=1.0, n=None, background=True)
            else:
                # at/above setpoint -> red solid
                self.led_heat.on()
            return

        # COOL state
        if self.state == STATE_COOL:
            if current_f > self.setpoint_f:
                # above setpoint -> cool ON -> blue fades
                self.led_cool.pulse(fade_in_time=1.0, fade_out_time=1.0, n=None, background=True)
            else:
                # at/below setpoint -> blue solid
                self.led_cool.on()
            return

    # -------- LCD logic --------
    def update_lcd(self, current_f: float, now_ts: float):
        # Line 1: date/time
        dt = datetime.now().strftime("%m/%d %H:%M:%S")
        line1 = dt[:LCD_COLS].ljust(LCD_COLS)

        # Toggle line 2 every DISPLAY_TOGGLE_SEC
        if (now_ts - self._last_display_toggle) >= DISPLAY_TOGGLE_SEC:
            self._last_display_toggle = now_ts
            self._display_mode = 1 - self._display_mode

        if self._display_mode == 0:
            # Line 2: current temperature
            line2 = f"Temp:{current_f:5.1f}F".ljust(LCD_COLS)[:LCD_COLS]
        else:
            # Line 2: state & setpoint
            state_label = "OFF" if self.state == STATE_OFF else ("HEAT" if self.state == STATE_HEAT else "COOL")
            line2 = f"{state_label} Set:{self.setpoint_f:3d}F".ljust(LCD_COLS)[:LCD_COLS]

        try:
            self.lcd.clear()
            self.lcd.write_string(line1)
            # Move to second line
            if hasattr(self.lcd, "cursor_pos"):
                self.lcd.cursor_pos = (1, 0)
            else:
                # RPLCD supports '\n' as well, but cursor_pos is more reliable
                self.lcd.write_string("\n")
            self.lcd.write_string(line2)
        except Exception:
            pass

    # -------- UART logic --------
    def uart_write(self, current_f: float, now_ts: float):
        if self.uart is None:
            return
        if (now_ts - self._last_uart) < UART_INTERVAL_SEC:
            return

        self._last_uart = now_ts
        msg = f"{self.state},{current_f:.1f},{self.setpoint_f}\n"
        try:
            self.uart.write(msg.encode("utf-8"))
        except Exception:
            pass

    # -------- Main loop --------
    def run_forever(self):
        # Startup message for LCD
        try:
            self.lcd.clear()
            self.lcd.write_string("Thermostat")
            if hasattr(self.lcd, "cursor_pos"):
                self.lcd.cursor_pos = (1, 0)
            else:
                self.lcd.write_string("\n")
            self.lcd.write_string("Starting...")
        except Exception:
            pass

        time.sleep(1.0)
        self._last_uart = time.monotonic()
        self._last_display_toggle = time.monotonic()

        while True:
            now_ts = time.monotonic()
            current_f = self.read_temp_f()

            self.update_leds(current_f)
            self.update_lcd(current_f, now_ts)
            self.uart_write(current_f, now_ts)

            time.sleep(0.2)


def main():
    t = Thermostat()
    t.run_forever()


if __name__ == "__main__":
    main()
