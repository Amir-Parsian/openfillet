# Hands-on mode: pick the model up

A CAD model on a screen has no weight. **Hands-on** mode gives it one. The parts lie on a floor under
gravity, and you handle them with the mouse: lift a part and let it drop, push one with another, press
a handle down on its hinge until it reaches its stop, pull a drawer out on its slide. While you hold
something, the view says what it weighs and how hard your hand is pulling.

It is there to give a feel for the product before it exists: how heavy the lid is in the hand, how far
the lever goes, whether the thing tips over when you press the button. Nothing you do in the mode
changes the model.

![A press in hands-on mode: its lever lifted to its stop, with the hand's pull shown beside it](images/hands-on.png)

## Using it

Open a project and click **Hands-on** in the 3D view's toolbar (or press **H** in the view, or choose
it in the command palette). The view steps back a little and switches to perspective, the grid becomes
the floor the model stands on, the parts get shadows, and everything that is not held settles under
its own weight.

| To | Do this |
| --- | --- |
| Pick a part up, carry it, put it down | Drag it. It hangs from the point you took it by. Let go and it falls. |
| Bring what you hold nearer or push it away | Scroll while you hold it. |
| Push a part over the floor | Drag it sideways or downwards: the hand does not go under the floor. |
| Push one part with another | Hold one and move it against the other. |
| Work a joint | Drag the part: a handle turns on its hinge, a slide slides, both as far as their limits. |
| Look from elsewhere | Drag the background to orbit, right-drag to pan, use the view cube and the view keys. |
| Start over | **Put back** in the panel lays every part where the model has it. |
| Leave | **Esc**, **H** again, the **Hands-on** button, or the panel's ✕. Every part is drawn where it was. |

The pointer becomes a hand over a part you can take. Pointing at a part shows its name and weight.

The timeline of a dynamics run ([simulation in the app](simulation-app.md)) moves the parts too, so it
closes when hands-on mode starts, and opening it leaves hands-on mode.

### What you feel

While you hold a part, a line runs from where you hold it to where your hand is, with the pull written
next to it: **`4.2 N (like 428 g)`** is the force of your hand, and the weight that would pull as hard.
Held still in the air, that is the part's weight; on a hinge, it is the share of the weight the hinge
does not carry; against a stop, it is how hard you are pushing. The panel says the same and shows the
pull as a bar against what the hand can do.

A hand is not infinitely strong. Choose it under **Hand** in the panel:

| Hand | Pulls with up to |
| --- | --- |
| Two fingers | 2 kg (20 N) |
| One hand (the default) | 15 kg (147 N) |
| Both hands | 40 kg (392 N) |
| A crane | anything |

A part that is too heavy for the hand stays down, as it would, and the panel says so. A hand also
gives a little: a heavy part hangs lower below the pointer than a light one.

### Joints

The panel lists the model's joints with where each one is now (an angle or a travel), and says when
one is at a stop. For each joint you choose how it behaves:

- **Moves freely** (the default): no friction worth mentioning. A lid falls shut, a lever drops.
- **Springs back**: a spring returns it to where it started, as in a push button or a door handle.
- **Stays where it is put**: friction holds it, as in a laptop hinge or a friction stay.

For the last two a slider from **Soft** to **Firm** sets the spring or the friction, from a quarter of
to four times what suits the weight the joint carries.

### The base

The assembly's grounded part is held in place, as if it were screwed to the bench: you work the
handle, and the housing stays. Clear **Hold the base in place** to handle the whole product: lift it
by its handle, tip it over, see how it lands. If nothing else could move, the base is free from the
start.

## What the mode is made from

Hands-on mode reads the model the way [`simulate_dynamics`](dynamics.md) does:

| In the model | In hands-on mode |
| --- | --- |
| Solids that are not in an assembly | A loose part each. |
| The parts of an assembly | A part each; sub-assemblies are one part. |
| Grounded parts | The base: held until you let go of it. |
| Parts joined by **fixed** joints | One part. |
| **Revolute**, **slider**, **cylindrical** and **ball** joints | Move, with their limits as stops. |
| Materials | Each part's weight, centre of gravity and inertia. |
| Parts without a material | Weighed at 1 g/cm³ (about a plastic). The panel's notes name them; set a material for the real weight. |
| A part without a joint that lies inside another's outline (a screw in its hole, a bearing in its seat) | Moves with that part. |
| Distance, parallel, perpendicular and angle joints | Not followed. A part that only such a joint holds is fixed to its partner. |
| Gears, belts, screws, rack and pinion | Not followed: their parts turn on their own joints, not together. |
| Meshes and surfaces | Stay where they are; nothing touches them. |

**About what you feel** at the bottom of the panel lists what was assumed for the model in front of
you.

The model's lowest point is the floor. Z is up.

## Limits

Hands-on mode is for feeling, not for measuring. For numbers (the force in a hinge, the torque a motor
needs, the time a part takes to fall) ask the copilot for a [dynamic simulation](dynamics.md).

- **Outlines are convex.** A part touches others, and the floor, as its convex hull (a rubber band
  round each solid). A peg does not go into a hole and nothing lies inside a housing unless a joint
  holds it there. Balls are exact, and cylinders roll on their round edges.
- **Parts whose outlines overlap as modelled** (a shaft through a bracket) pass through each other,
  because they could not be pulled apart otherwise. The panel's notes name such pairs.
- **Parts are rigid** and their material is uniform. Nothing bends, snaps or breaks.
- **The hand** is a spring with a limited force and a mass of its own. It takes hold at one point and
  cannot twist a part. The pointer says where it is on the screen, not how deep: in depth it follows
  the part, so a lever is not pulled sideways off its hinge. Scroll to move what you hold in depth.
- **Friction, bounce and rolling resistance** are the same for every material.
- **A large assembly** runs in slow motion when the computer cannot keep up, and the panel says so.
  Collisions are worked out in the browser.
- The mode is in the app's 3D view (desktop app and `openfillet serve`), not in the FreeCAD add-on's
  panel. It has been used with a mouse and a trackpad; touch screens have not been tried.

## For developers

`GET /api/projects/<id>/physics` answers what the page simulates: `bodies` (name, label, the 3D
view's `objects` that show it, `held`, `mass` in kg, `cog` in mm, `inertia` in kg mm², and `shapes`:
convex hulls as points, planes and edges, spheres, and round edges), `joints` between bodies by index
(`kind`, `point`, `axis`, the current `angle` or `length` and their limits), the `floor` height and
`notes`. It is built by `openfillet/scene/handson.py` (reading the document) and
`openfillet/dynamics/handson.py` (pure Python: which parts move as one, what is left out and why).

The page runs `web/static/physics.js` on that description: a position-based rigid-body engine with
fixed steps of 1/480 s, which stops computing when everything is at rest. `web/static/handson.js`
connects it to the viewer, which draws every object with the pose it is given
(`viewer.setPoses`). The engine has no dependencies and its own tests: `node --test tests/js`.
