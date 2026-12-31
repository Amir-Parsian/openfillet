# Dynamic simulation

`simulate_dynamics` answers "what does this mechanism do when I let go?". It simulates an assembly
**over time as rigid bodies**: the parts have mass, gravity pulls on them, joints hold them together,
motors, springs and forces drive them, and they land on a floor or on each other. It reports where
every joint went and how fast, the forces in the joints, what a motor has to deliver, and what touched
what and when.

A [motion study](assemblies.md#motion-studies) moves a joint through a range and looks for collisions;
it has no time, mass or forces. This tool is the other half: time, mass and forces, with the joints
free to move as physics says.

It is a design check, not a certification. Read [Limits](#limits) before you rely on a number.

## Using it

In chat, ask in your own words:

- *"Let the arm fall from where it is. How fast does it hit the stop, and what is the force in the hinge?"*
- *"What torque does the motor need to lift the lid to 90 degrees in half a second?"*
- *"Put a 0.2 N m/deg spring in the hinge. Where does the flap settle, and does it oscillate?"*
- *"Run the crank at 300 rpm for one second. What are the forces in the piston pin?"*
- *"Drop the housing from 300 mm onto the floor. Where does it end up? Make a GIF."*
- *"Does the ball roll off the ramp before the gate closes?"*
- *"Drop the pin over the hole in the plate. Does it go in, and where does it end up?"*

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

A part collides in one of two ways:

- as its **convex hull**: the tightest shape without dents around it. A box, a wedge or a cylinder is
  exact, and it is fast; a hole, a bracket's inner corner or a bowl's hollow is filled in.
- as its **real shape**, with its holes, pockets, slots, hollows and inside corners. A pin drops into a
  hole and stands on its bottom, a ball rolls in a bowl or along a channel and stays in it, a part
  stops in the inside corner of a bracket, a latch catches behind a hook.

`contact_shape` chooses for the run:

| `contact_shape` | Parts collide as |
| --- | --- |
| `auto` (default) | Their real shape where it matters: a part of whose convex hull more than 2 % is empty, and a part with another part inside its hull at the start (a pin that is in its hole already). The hull for the rest. |
| `hull` | Convex hulls, all of them. |
| `real` | Real shapes, all of them. |

`real_shapes` and `hull_shapes` name parts that collide the one way or the other whatever
`contact_shape` says: `real_shapes: ["Plate"]` for a small hole in a large plate, which `auto` leaves
filled in (it is less than 2 % of the plate), `hull_shapes: ["Housing"]` for a part whose hollows no
other part goes into. The result says under `contact_shapes` what each part collided as, and why.

Balls are exact balls against either kind, and full circular edges (a wheel's rims) roll smoothly on
the floor. On the floor, a real shape stands on its outermost points like a hull.

A real shape is the triangles of the part's surface (up to 4000) with a grid of distances around them:
40 000 cells for a part, so about 3 mm cells for a part 100 mm across (`cell_mm` under
`contact_shapes`), fewer cells each when more than ten parts have real shapes. Faces, edges and
corners are where the surface has them whatever the size of a cell: a 10 mm pin goes into a 10.4 mm
hole and stands on its bottom to a few thousandths of a millimetre. What is smaller than a cell is
another matter: a hole, slot or step smaller than a cell may not be felt, and round faces are felt as
the flat pieces of their triangles. `notes` gives the cell size of the run.

Parts connected by a joint don't collide with each other (their shapes meet at the joint); the joint's
limits are their stops. Parts that already overlap at the start pass through each other, and the
result lists them under `not_colliding`. Overlap is judged on the shapes they collide as: a pin
standing in its hole overlaps the plate's hull but not its real shape. Real shapes that are less than
about 5 % of a cell in each other count as touching, so a snug fit collides.

## What comes back

- `moving`: each body with its mass, how far it moved and turned, where its centre of gravity ended,
  its top and final speed.
- `joints`: for each joint the angle or travel (start, end, minimum, maximum, top speed), the force
  and moment it carried (peak with its time, and at the end), and where they apply: the motor's
  torque or force, power and work, and the torque or force of stops, springs and friction.
- `contacts`: who touched whom, when first, the peak and final force.
- `contact_shapes` (with `contacts`): each part with what it collided as (`real shape`, `convex hull`
  or `ball`), why, and for a real shape the size of its cells and the number of its triangles.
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

A run that would take more than a minute of computing stops early and says so. Halving the time step
shows how much a result depends on it.

Checked against known answers (in `tests/test_dynamics.py`): the period of a pendulum to 0.01 %, the
hinge force of a falling rod, energy of a double pendulum, spring-mass frequency, the torque that
holds an arm, the work of lifting it, friction on a slope, rolling balls and cylinders, restitution.

Real shapes (in `tests/test_dynamics_concave.py`, on meshes with known shapes): the distance from a
box, a sphere and a plate with a blind and a through hole, inside and outside, to 0.04 cells, and its
direction to within the mesh's own facets; a pin dropped into a blind hole with 0.2 mm of clearance
stands on its bottom to 0.002 mm and presses on it with its weight to 0.2 %; a ball in a hemispherical
bowl swings with the period of a pendulum as long as the bowl's radius less the ball's, sliding without
friction and 18 % slower rolling with it (both to 1 %, at a 0.5 ms step), and with dampers stops
within a millimetre of the lowest point; a box sliding into the inside corner of an L bracket stops
against both walls to 0.01 mm; a ball rolls down a tilted channel between its walls at the speed of a
rolling ball to 1 %; bouncing without friction never gains energy. With FreeCAD
(`tests/freecad/test_dynamics_concave_freecad.py`): a pin over a plate with a hole, and a ball in a cup
cut from a block with a sphere.

## Limits

- **Rigid bodies.** Parts don't bend or break; use [stress analysis](fem.md) with the joint forces from
  here for that. Stops and impacts are instantaneous, so the *peak* force of an impact is not a real
  number (it depends on the time step); forces while resting, swinging and being driven are.
- **Contact shapes.** As a convex hull a part has no holes or hollows, and `auto` takes the real shape
  only where more than 2 % of the hull is empty or a part starts inside it: name a part with a small
  hole in `real_shapes` when something should fall into it. Round parts other than balls collide as
  polygons with about 64 corners as hulls (only on the floor do their circular edges roll exactly),
  and as the triangles of their surface as real shapes.
- **Resolution of real shapes.** What is smaller than a cell of the part's grid (`cell_mm`: about 1/35
  of the part's size) may not be felt: small holes in large parts, fine teeth, threads, knurls. Make
  the part smaller (split a large plate from the detail that matters) or use hulls. Round walls are
  felt as flat pieces, to about 0.03 mm for a 100 mm bowl, so a ball released in the plane of a bowl
  drifts out of that plane by a few percent of its swing, and it comes to lie within a millimetre of
  the lowest point, not on it.
- **Fast and thin.** Contact is checked at each step. As hulls, a thin part moving faster than its
  thickness per step can pass through another. With a real shape, the corners of the other part are
  followed through the step and stopped at the wall they cross, but a wall thinner than a cell can be
  passed, and so can any wall by a ball that moves more than its radius and the wall in one step.
- **Balls on curved walls.** A ball sliding or rolling in a hollow loses a little energy at each step:
  about 4 % of a swing's energy over five swings in a 100 mm bowl at a 0.5 ms step, 7 % at 1 ms.
  `time_step` reduces it. A ball that went round in a hollow keeps a slow spin about the vertical,
  which nothing in a contact at one point stops: the run then does not report it at rest although it
  lies still (see its `end_speed_mm_s`). A pin without friction keeps turning in its hole the same way.
- **Cost of real shapes.** Preparing one takes 0.1 to 1.5 s, once per run; after 20 s of preparing, the
  remaining parts stay hulls and `notes` says which. A pair with a real shape takes about five times
  as long per step as a pair of hulls (a ball against a real shape takes no longer than hulls).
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
