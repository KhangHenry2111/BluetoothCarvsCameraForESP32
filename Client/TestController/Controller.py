"""
pip install pygame-ce
python controller_cmd.py   (Ctrl+C để thoát)
"""
import os
import time

os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"  # nhận input khi cửa sổ không focus

import pygame

POLL_HZ = 30


def main():
    pygame.init()
    pygame.joystick.init()
    js = None

    try:
        while True:
            pygame.event.pump()

            if js is None:
                if pygame.joystick.get_count() > 0:
                    js = pygame.joystick.Joystick(0)
                    os.system("cls" if os.name == "nt" else "clear")
                    print(f"Connected: {js.get_name()}")
                    print(f"Axes: {js.get_numaxes()} | Buttons: {js.get_numbuttons()} | Hats: {js.get_numhats()}\n")
                else:
                    print("\rWaiting for controller...        ", end="", flush=True)
                    time.sleep(0.5)
                    continue

            if pygame.joystick.get_count() == 0:
                js = None
                continue

            axes = " ".join(f"{js.get_axis(i):+.2f}" for i in range(js.get_numaxes()))
            pressed = [str(i) for i in range(js.get_numbuttons()) if js.get_button(i)]
            hat = js.get_hat(0) if js.get_numhats() else (0, 0)

            line = f"AXES [{axes}] | BTN {','.join(pressed) or '-':<12} | HAT {hat}"
            print("\r" + line.ljust(100), end="", flush=True)

            time.sleep(1 / POLL_HZ)
    except KeyboardInterrupt:
        print("\nBye")
    finally:
        pygame.quit()


if __name__ == "__main__":
    main()