from machine import Pin
import time


IN1 = Pin(16, Pin.OUT)
IN2 = Pin(17, Pin.OUT)
IN3 = Pin(22, Pin.OUT)
IN4 = Pin(23, Pin.OUT)


def stop():
    IN1.value(0)
    IN2.value(0)
    IN3.value(0)
    IN4.value(0)


try:
    stop()
    print("Motor test: forward for 1 second")
    IN1.value(0)
    IN2.value(1)
    IN3.value(1)
    IN4.value(0)
    time.sleep(1)
finally:
    stop()
    print("Motor test: stopped")
