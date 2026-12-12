from machine import Pin, time_pulse_us
import time


TRIG_PIN = 5
ECHO_PIN = 21

trig = Pin(TRIG_PIN, Pin.OUT)
echo = Pin(ECHO_PIN, Pin.IN)
trig.value(0)


def read_distance_cm():
    trig.value(0)
    time.sleep_us(5)
    trig.value(1)
    time.sleep_us(10)
    trig.value(0)

    pulse_us = time_pulse_us(echo, 1, 30000)
    if pulse_us < 0:
        return None

    return pulse_us * 0.0343 / 2


print("Ultrasonic test on GPIO{} / GPIO{}".format(TRIG_PIN, ECHO_PIN))
print("Sensor VCC should be connected to ESP32 5V.")
print("ECHO must go through a voltage divider before GPIO{}.".format(ECHO_PIN))
print("Place a flat target about 10-100 cm in front of the sensor.")

try:
    while True:
        distance = read_distance_cm()
        if distance is None:
            print("No echo: check sensor power, wiring, and target.")
        else:
            print("Distance: {:.1f} cm".format(distance))
        time.sleep_ms(500)
finally:
    trig.value(0)
