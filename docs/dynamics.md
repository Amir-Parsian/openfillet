# Dynamic simulation

`simulate_dynamics` answers "what does this mechanism do when I let go?". It simulates an assembly
**over time as rigid bodies**: the parts have mass, gravity pulls on them, joints hold them together,
motors, springs and forces drive them, and they land on a floor or on each other. It reports where
every joint went and how fast, the forces in the joints, what a motor has to deliver, and what touched
what and when.

A [motion study](assemblies.md#motion-studies) moves a joint through a range and looks for collisions;
it has no time, mass or forces. This tool is the other half: time, mass and forces, with the joints
free to move as physics says.

To handle the model yourself instead (lift a part, push it, press a handle with the mouse and see
what it weighs), use the 3D view's [hands-on mode](hands-on.md).

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"Let the arm fall from where it is. How fast does it hit the stop, and what is the force in the hinge?"*
- *"What torque does the motor need to lift the lid to 90 degrees in half a second?"*
- *"Put a 0.2 N m/deg spring in the hinge. Where does the flap settle, and does it oscillate?"*
- *"Run the crank at 300 rpm for one second. What are the forces in the piston pin?"*
- *"Drop the housing from 300 mm onto the floor. Where does it end up? Make a GIF."*
- *"Does the ball roll off the ramp before the gate closes?"*

The copilot loads the tool on request (`load_tools`, group `dynamics`), runs it on the assembly and
reads the result. The assembly needs joints (see [Assemblies](assemblies.md)) and its parts need mass:
a material per part (`set_material`), or a `density` for the ones without.

## What is simulated

| In the assembly | In the simulation |
| --- | --- |
| Grounded parts | Stay where they are. `hold` keeps more parts in place. |
| Parts joined by **fixed** joints | Move as one body. |
| **Revolute**, **slider**, **cylindrical**, **ball** joints | Move freely; revolute, slider and cylindrical joints can be driven (below). |
| Joint limits (`min_angle`, `max_length`, ...) | Stops: the joint cannot pass them, and the report says when it reached one and how fast. |
| Sub-assemblies | One rigid part each. |
| Materials | Mass, centre of gravity and inertia of each part. |
| Gears, belts, screws, rack and pinion; distance, parallel, perpendicular and angle joints | Not simulated. The tool stops and names them; `ignore_joints` runs without them. |

Parts with no joint and no ground are free bodies: they fall.

## Driving joints

`joints` lists what acts in a joint; joints not listed move freely. Angles are in degrees and lengths in
mm, on the joint's own scale (its `position`, as `add_joint` and `motion_study` report it).

| Setting | Meaning | Turning joint | Sliding joint |
| --- | --- | --- | --- |
| `speed`, `ramp` | A motor that holds a speed; `ramp` seconds to reach it (default: it starts at that speed) | deg/s | mm/s |
| `move_to`, `move_time` | A motor that moves to a position, starting and stopping gently, and holds it | deg | mm |
| `torque` / `force` | A constant torque or force on the joint's second part | N m | N |
| `stiffness`, `rest` | A spring in the joint, relaxed at `rest` (default: where the joint is now) | N m/deg | N/mm |
| `damping` | A damper | N m s/deg | N s/mm |
| `friction` | Dry friction: holds until the load exceeds it, then resists | N m | N |
| `initial_speed` | The speed at the start | deg/s | mm/s |

A cylindrical joint both turns and slides; `motion: "slide"` makes an entry about its sliding.

A motor reaches its position whatever it takes, and the report says what it took: the torque or force
over time (peak, RMS, at the end), the power, and the work. A driven joint ignores its limits. For
"is a 2 N m motor enough?", apply `torque: 2` instead and see how far the joint gets.

## Forces, springs and starting velocities

- `forces`: a force (N) and/or torque (N m) on a part, in document coordinates, at a point (`at`,
  default the centre of gravity), between two times (`from`, `to`). With `follow` it turns with the part.
- `springs`: a spring (N/mm), damper (N s/mm) and constant push (N, `force`: a gas strut) between a
  point on one part and a point on another, or a fixed point in space (leave the part out). The spring
  is relaxed at `free_length` (default: its length at the start).
- `velocities`: the velocity (mm/s) and angular velocity (deg/s) parts start with.
- `gravity`: m/s², default `[0, 0, -9.80665]`. `[0, 0, 0]` switches it off; a tilted vector is a slope.

## Floor and contact

- `floor`: the height (Z, mm) of a floor. Parts land on it, slide, tip over, roll and come to rest.
- `contacts: true`: parts also collide with each other.
- `friction` (default 0.5) and `restitution` (bounce, 0 to 1, default 0) apply to both.

Each solid collides as its **convex hull**: the tightest shape without dents around it. A box, a wedge or
a cylinder is exact; a bracket's inner corner or a bowl's hollow is filled in. Balls are exact balls,
and full circular edges (a wheel's rims) roll smoothly on the floor.

Parts connected by a joint don't collide with each other (their shapes meet at the joint); the joint's
limits are their stops. Parts whose hulls already overlap at the start pass through each other, and
the result lists them under `not_colliding`.

## What comes back

- `moving`: each body with its mass, how far it moved and turned, where its centre of gravity ended,
  its top and final speed.
- `joints`: for each joint the angle or travel (start, end, minimum, maximum, top speed), the force
  and moment it carried (peak with its time, and at the end), and where they apply: the motor's
  torque or force, power and work, and the torque or force of stops, springs and friction.
- `contacts`: who touched whom, when first, the peak and final force.
- `events`: stops reached, first contacts and coming to rest, with their times and speeds.
- `energy_J`: kinetic energy at the start, peak and end, and the change of potential and total energy.
  Without friction, damping, stops or impacts the total stays put.
- `series`: a few rows of the main quantities over time (`report` sets how many).
- `end_placements`: where the parts ended, as placements.

Forces and torques in the time series are averages over the time since the previous sample.

More:

- `until: {joint, value}` ends the run when a joint reaches a value and reports when it did and how
  fast: "how long until the arm is down?".
- `stop_at_rest: true` ends the run once everything has been still for 0.1 s.
- `csv` writes every sample: joint positions and speeds, joint forces, spring lengths and forces, part
  positions and speeds, contact forces, energy.
- `frames` renders moments of the run as one image; `path` writes them as an animated GIF, played at
  the speed it happened as far as GIF timing allows.

The document is not changed: the simulation runs on numbers read from the assembly, and for the images
the parts are put where the simulation had them and then back (`restored: true`).

## Time and accuracy

`duration` (default 2 s) is simulated in steps of 1 ms or less: the step is shortened for fast joints
(about a degree per step) and for stiff springs (thirty steps per oscillation). `time_step` (ms) sets
it yourself. `steps` (default 100) is the number of samples reported, not the accuracy.

With a spring too stiff for the step (possible when you set `time_step`, or for very long runs) the
spring is integrated implicitly: stable, but its oscillation is damped numerically. The result says
so in `notes`.

A mechanism with a motor at a speed, or a joint with `initial_speed`, starts with all its parts moving
as its joints make them move, so nothing is jerked to speed in the first step. Where no such speeds
exist, `notes` says that the speeds at the start are an estimate. The usual cause is a joint driven
from a dead point of its mechanism (a rocker at the end of its swing cannot move the crank): start a
little away from it, or drive another joint.

In each step the joints are solved one after the other, a few times over. That is enough for most
mechanisms. Where a light part moves a heavy one (a thin crank with a heavy coupler, a light arm that
carries a heavy one) it is not: the joint forces would arrive many steps late, the energy would drift
and the motor torque come out wrong. Such a mechanism is recognised in its first 32 steps, and its
joints are then solved until they agree in every step, which takes two to five times as long. (One
that starts from rest shows it only once it moves, after some milliseconds; with a `time_step` far
below 1 ms it is not recognised and runs as other mechanisms do.) If the joints do not come to agree
in some steps, `notes` says in how many, and that the forces, torques and energy there are an
estimate. The usual cause is a mechanism that cannot move the way it is driven: it locks, or a driven
joint pushes it against a stop.

A run that would take more than a minute of computing stops early and says so. Halving the time step
shows how much a result depends on it.

Checked against known answers (in `tests/test_dynamics.py`): the period of a pendulum to 0.01 %, the
hinge force of a falling rod, energy of a double pendulum, spring-mass frequency, the torque that
holds an arm, the work of lifting it, the kinetic energy a driven four-bar starts with and still has
after a turn (also with a coupler 500 times as heavy as its crank), the energy that joint friction
takes, friction on a slope, rolling balls and cylinders, restitution.

## Limits

- **Rigid bodies.** Parts don't bend or break; use [stress analysis](fem.md) with the joint forces from
  here for that. Stops and impacts are instantaneous, so the *peak* force of an impact is not a real
  number (it depends on the time step); forces while resting, swinging and being driven are.
- **Convex contact.** A part collides as its convex hull, so a pin does not go into a hole and a ball
  does not sit in a bowl. Round parts other than balls collide with other parts as polygons with about
  64 corners (only on the floor do their circular edges roll exactly). Contact is checked at each step:
  a thin part moving faster than its thickness per step can pass through another.
- **Joints.** Gears, belts, screws and rack-and-pinion couplings, and distance, parallel,
  perpendicular and angle joints are not simulated. Joints have no play, and friction only where you
  set it. Two joints that hold the same thing (two hinges on one door) share their load in a way the
  simulation cannot know: trust their sum, not the split.
- **Mass.** Parts are solid and of one material each, as in `assembly_properties`. A purchased part
  modelled as a solid block weighs too much.
- **One floor**, level, at a Z height. Ramps and walls are grounded parts with `contacts: true`.
- **Not real time, not control.** Motors follow a speed or a move; there are no controllers, sensors
  or changing loads beyond a force switched on and off.
- Pure Python: a few bodies over a few seconds take a second or two; dozens of parts in contact take
  much longer.
