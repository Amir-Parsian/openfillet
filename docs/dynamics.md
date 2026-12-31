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
- *"The motor turns the pinion at 120 rpm against 5 N m on the output gear. What is the tooth force?"*
- *"What torque does the screw's motor need to lift the 2 kg carriage?"*
- *"Take the forces on the connecting rod at its worst moment and check its stress."*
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
| **Gears**, **belt**, **rack and pinion**, **screw** joints | Couple the joints they connect: one turns or slides the other by the ratio, and torque goes both ways (see [Gears, belts, racks and screws](#gears-belts-racks-and-screws)). |
| **Distance**, **parallel**, **perpendicular**, **angle** joints | Hold what they hold now: a distance between vertices, straight edges and flat faces, or a direction (see [Distance and direction joints](#distance-and-direction-joints)). |
| A joint the simulation cannot follow | The tool stops and names it, with the reason; `ignore_joints` runs without it. |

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

## Gears, belts, racks and screws

A gears, belt, rack-and-pinion or screw joint ties the positions of other joints together. The
simulation reads the same relation [motion studies](assemblies.md#motion-studies) follow and holds it
at every step, so a torque on one side arrives on the other multiplied by the ratio, in both
directions, and each side feels the other's inertia (a wheel that turns half as fast counts a
quarter). Nothing is lost on the way: there is no efficiency or tooth friction (set `friction` on a
joint for a loss you know).

| Joint | What is held | Reported |
| --- | --- | --- |
| `gears` | The two gears turn opposite ways, by the ratio of the pitch radii. Parallel axes (spur, helical), bevel gears, crossed helical gears, worm drives and hypoid gears, gear trains and planetary trains, as a motion study follows them. | The torque it puts into each joint; the tooth force. |
| `belt` | The pulleys turn the same way, by the ratio of the radii. Also a planet in its ring gear. | The torque it puts into each joint; the belt pull (tight side less slack side). |
| `rack_pinion` | The rack slides by the pinion's pitch radius times its turn. | The force on the rack's slider, the torque on the pinion's joint; the rack force. |
| `screw` | The nut travels by the `pitch` (the lead) per turn of the screw relative to the nut, right-handed. | The force along the thread and the torque about it. |

Each is listed under `couplings` with its ratio (or lead) and what it transmitted over time: the peak
with its time, the RMS and the value at the end. The CSV and the time series carry the same columns.
A positive torque on a joint turns its second part the way its angle counts.

**Where the force acts.** When the pitch radii say where the teeth touch, the coupling pushes the two
parts there, along the common tangent of the pitch circles, and the bearings of both carry that push:
the joint forces include the tooth force. That is the case for

- gears on parallel axes whose pitch radii add up to the distance between the axes (within 2 %),
- a planet in a ring gear (a belt joint whose radii differ by that distance), the ring held or turning,
- a rack on its pinion.

Otherwise the coupling acts as torques (and forces) in the joints it couples, and the joint forces
leave out what the teeth or the belt put on the bearings; the entry's `acts` says which it was, and
for gears whose radii do not fit the distance a note says so. That is always the case for belts (the
tension is not known), bevel gears (their thrust), crossed helical gears, worm drives and hypoid
gears. The tooth force is then the torque over the pitch radius given for the gear, for parallel and
bevel gears; crossed helical, worm and hypoid gears get none, since their radii only give the ratio.
The tooth force is the tangential part only: the pressure angle's separating force and a helix
angle's thrust are not in it.

**What is refused.** A coupled joint moves with its partner, so it cannot have a motor or a starting
speed of its own: "*Motor and Output are both driven or given a starting speed, but the joints and
couplings between them leave them one motion*". Drive one and read the other. A driven joint that the
couplings lock (three gears in a ring, a gear in mesh with a held one) is refused the same way; without
a motor such a joint stays still, and a note names it. A coupling whose joint is in `ignore_joints`,
and a gears joint whose gears have no joints to turn on, are named with the reason.
Two couplings that say the same thing (a second planet on the same sun and ring) run, with a note:
how the load is shared between them cannot be known.

## Distance and direction joints

These joints hold the value they have when the run starts.

| Joint | Between | Holds |
| --- | --- | --- |
| `distance` | two vertices | their distance: a rod with a ball joint at each end |
| | a vertex and a straight edge | the vertex's distance from the edge's line |
| | a vertex and a flat face | the vertex's height over the face |
| | two straight edges | the edges parallel, and their distance |
| | a straight edge and a flat face | the edge's height over the face and its angle to it |
| | two flat faces | the faces parallel and their gap: they slide on each other |
| `parallel` | any two references | the two axes of the joint parallel (they may still turn about themselves and move apart) |
| `perpendicular`, `angle` | any two references | the angle between the two axes of the joint, nothing else |

A distance joint on a circle, a cylinder, a sphere, a cone, a curved edge or an origin element is
refused by name ("*Rest is a distance joint between a flat face and a cylinder, which the simulation
cannot follow*"): what FreeCAD holds there differs from case to case, and it has not been checked.
So is a distance of zero between two vertices (that is a ball joint) and an angle joint whose axes
are parallel. `ignore_joints` runs without the joint.

They are listed under `joints` with what they hold (`holds`), the force and the moment they carried.
They have no position of their own, so they cannot be driven.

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
- `couplings`: for each gears, belt, rack-and-pinion and screw joint what it transmitted (above).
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

The model is not changed: the simulation runs on numbers read from the assembly, and for the images
the parts are put where the simulation had them and then back (`restored: true`).

## Loads for a stress analysis

Parts here are rigid. To see whether one of them holds, take the forces on it at one moment and give
them to [stress analysis](fem.md): `loads_on` names the part (name or label), and `loads_at` the time
in seconds. Without `loads_at` it is the moment a joint of the part carried its largest force (for a
part without joints, its hardest contact).

`part_loads` lists everything that acted on the part in that time step:

- each joint's force (N) at the joint's point, and its moment (N m), with what a motor, stop, spring
  or friction in the joint added (`includes`);
- tooth forces at the pitch point, the torques of couplings that act in joints, a screw's thread force
  and torque;
- springs, applied forces, and contacts (one force per neighbour, where its contact forces centre);
- the part's mass, centre of mass, linear acceleration, angular velocity and angular acceleration,
  and gravity.

**Coordinates.** Everything is in the part's own coordinates: the document's, with the part where it is
in the document now (where the run started), not where it was at that moment. A force on an arm that
has swung 90 degrees is turned back with the arm, so it fits the arm's faces as `analyze_stress` sees
them. `frame` in the result says so. Gravity is turned the same way, so for a part that has turned it
no longer points along -Z.

**Balance.** For a part that moves on its own, `balance` adds the loads and the weight and compares
them with the mass times the acceleration, and the moments about the centre of mass with what turns
the part. The forces agree to rounding (the acceleration is the change of velocity over the step);
the moments agree to the size of the time step. If more than 3 % of the largest is left over,
`balanced` is false and a note says not to use the loads as they are.

**`analyze_stress_arguments`** has the same loads as arguments for `analyze_stress`:

- `object`: the part;
- `loads`: each force as `{"faces", "force", "direction", "point"}` and each moment as
  `{"faces", "moment"}`;
- `gravity: true`, and `gravity_direction` when gravity is not along -Z for the part;
- `rotation`: the part's spin as `{"rpm", "axis", "point"}` about an axis through its centre of mass;
- `inertia_relief: true` for a part that moves: the loads are in balance with the part's own
  acceleration, not with a support.

The **faces** of a joint's load are the joint's own on that part: the face it references, or for the
rim of a hole or a shaft the round face that ends there. A joint on a vertex or a straight edge, a
tooth force, a spring, an applied force and a contact have no face the simulation could name: their
`faces` are empty, `faces_to_choose` lists them with what to pick, and the copilot fills them in from
the part's topology before it runs the analysis.

Three cases differ:

- A **held** part (grounded, in `hold`, or fixed to one that is) has no acceleration to balance the
  loads: the arguments have no `inertia_relief`, and a note says what its support carries. Fix the
  faces that hold it (`fixed_faces`).
- A part **fixed to other moving parts** moves as one body with them. With one fixed joint, that
  joint's load is what the others leave for it to carry (the mass times the acceleration, less them)
  and is listed with the joint's faces. With several, how they share the load is not known: it is
  not listed, and the note says to fix those faces instead.
- At a **blow** (a stop reached, a part landing) the force is spread over one time step, so it
  depends on the step. The note says so; ask for another moment with `loads_at`.

While a part's loads are taken, the joints of its mechanism are solved together rather than one after
the other, so that their forces agree within each step. A run with `loads_on` can take longer, and
its other numbers can differ slightly from the same run without it.

## In the 3D view

In the web and desktop app the run can be played: a timeline under the 3D view moves the parts through
the run (play, pause, scrub, 1× to 0.1×, loop) with the events marked on it, a chart under it draws the
joint positions, speeds, forces, motor torque and power, and energy over time with a cursor that follows,
and **Download CSV** gives every sample. The model itself is not moved. Every run is also kept as a study
under **Simulations** in the sidebar, where it can be run again after the assembly changed, with the old
and new numbers side by side. See [Simulation in the app](simulation-app.md).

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
joint pushes it against a stop. Mechanisms with gears, belts, racks or screws, with distance, parallel,
perpendicular or angle joints, or run with `loads_on` are not solved this way: the joints such a
coupling ties are solved together, which agrees within the step, and the rest of the mechanism is gone
over the usual few times.

A run that would take more than a minute of computing stops early and says so. Halving the time step
shows how much a result depends on it.

Checked against known answers (in `tests/test_dynamics.py`): the period of a pendulum to 0.01 %, the
hinge force of a falling rod, energy of a double pendulum, spring-mass frequency, the torque that
holds an arm, the work of lifting it, the kinetic energy a driven four-bar starts with and still has
after a turn (also with a coupler 500 times as heavy as its crank), the energy that joint friction
takes, friction on a slope, rolling balls and cylinders, restitution.

Couplings, distance and direction joints and part loads (in `tests/test_dynamics_couplings.py`, and
on real assemblies in `tests/freecad/test_dynamics_couplings_freecad.py`): two geared wheels speeding
up as the reflected inertia says, with the tooth force and the bearing forces; a geared pendulum's
period and energy; the motor torque that carries a load through a gear pair; a train of three gears;
a planetary train's ratio; a screw lifting a mass (torque = weight x lead / 2 pi) and a mass turning
a screw; a weight on a rack turning its pinion; a distance joint as a pendulum of that length; the
moment a parallel, perpendicular or angle joint holds; and the hinge force, acceleration and balance
of a pendulum at the bottom of its swing, in the part's own coordinates.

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
- **Joints.** Joints have no play, and friction only where you set it. Two joints that hold the same
  thing (two hinges on one door) share their load in a way the simulation cannot know: trust their
  sum, not the split. Distance joints are simulated between vertices, straight edges and flat faces
  only; on round faces, circles and origin elements they are refused by name.
- **Couplings are ideal.** Gears, belts, racks and screws have no backlash, no stretch and no losses:
  there is no efficiency, so a worm drive or a screw that would lock in reality runs backwards here
  (put `friction` on a joint to hold it). The tooth force is the tangential force at the pitch
  radius; the separating and axial forces of the pressure and helix angles are not computed. Belts,
  bevel gears, crossed helical gears, worm drives and hypoid gears act as torques in their joints, so
  the bearing forces of those joints leave out the belt's tension and the teeth's thrust. Where two
  couplings repeat each other the split between them is not known.
- **Part loads** are those of one time step. After a sudden change (a stop, a landing) they depend on
  the step. Moments balance to the size of the step, forces exactly. They are the loads of a rigid
  part: what the part's own flexing would add or take away is not in them.
- **Mass.** Parts are solid and of one material each, as in `assembly_properties`. A purchased part
  modelled as a solid block weighs too much.
- **One floor**, level, at a Z height. Ramps and walls are grounded parts with `contacts: true`.
- **Not real time, not control.** Motors follow a speed or a move; there are no controllers, sensors
  or changing loads beyond a force switched on and off.
- Pure Python: a few bodies over a few seconds take a second or two; dozens of parts in contact take
  much longer.
