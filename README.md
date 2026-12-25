# A treadmill that follows my heart rate

![The coach's screen during a simulated jog](docs/coach-screen.jpg)

I have a Horizon 7.0AT folding treadmill. A laptop across the room listens to it and to a Polar H10 chest strap over Bluetooth, and changes the belt speed to keep a jog at the right effort. I press start and jog.

When I say "we" I mean me and Claude Code. I run on it and say what felt wrong, and Claude writes the code and studies the recordings.

It's a hobby project built around one treadmill, one laptop and one person. It isn't medical advice, and my own heart data isn't in the repo: every heart number here is a made-up example.

This is a cleaned-up copy. The laptop app that ties everything together stays home, because it's full of things specific to my house. What's here is the coaching, the Bluetooth code, the screen and the tests. The strap code is a shortened version, so try it before you trust it.

## How a jog goes

1. **Warm-up** at 4 mph until my heart rate comes up, five minutes at most.
2. **Steady** for 15 minutes, flat.
3. **Climb** for 15 minutes at a 15% incline, at a slower speed.
4. Back to flat until I press stop.

The laptop shows heart rate, target, speed and what's coming next, in numbers big enough to read while running. Anything bigger than a small change gets a three-second countdown first.

## How it picks the speed

There are two loops. The inner one nudges the belt speed to hold a target heart rate. The outer one moves that target, using a number called alpha1.

Alpha1 comes from the tiny variations in time between heartbeats. It drops as exercise gets harder, and around 0.75 is commonly used as the edge of easy effort. We aim for 0.85, a little on the easy side. It's a noisy number, so most of the work has been in not overreacting to it.

## Safety

- If I touch the speed or incline buttons, I have control until the next phase.
- If the strap goes quiet, the speed holds where it is.
- The coach never starts or stops the belt, and it won't send a speed over 8 mph or an incline over 15%.
- Pressing stop on the treadmill ends the coaching.

## What went wrong

- One noisy reading slowed me from 4 mph to 3 for no reason.
- A five-minute pause ended the coaching, and the screen said it wasn't recording.
- A 17-second Bluetooth dropout at minute 28 made it think a new jog had started. It went back to the warm-up speed in the middle of a climb, and I had to stop the belt.

After a few of these I asked for a system that only gets better. Now every change is tested on past jogs and a simulated runner first, and it won't install if any score gets worse. (The past jogs aren't included, so the check here uses the simulated runner.)

## What's in the repo

| File | What it is |
|---|---|
| `coach.py` | The coaching rules, with no Bluetooth in them so they can be tested |
| `capture_all.py`, `ftms_parse.py` | Talking to the treadmill and reading its data |
| `strap.py`, `strap_stress.py` | The heart strap, and the math for alpha1 |
| `screen.py` | The full-screen display |
| `coaching.example.json` | Example settings. Copy it to `coaching.json` and change the numbers |
| `sim_coach.py`, `ratchet.py` | The simulated runner, and the check that blocks a worse version |

## If you try this

The treadmill speaks a standard Bluetooth protocol called FTMS, so the reading side should work with many others. Writing to a treadmill moves a belt someone may be standing on. Test with nobody on it, and keep the safety key clipped on.
