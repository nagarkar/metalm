# State machines and active objects

Scope: every design that uses hierarchical state machines (HSMs) and active objects (AOs), in any
language (QP/C++, QP/C, miros, XState). When to choose them at all: `architecture.md`. Sources:
Samek, "A Crash Course in UML State Machines" (state-machine.com/doc/AN_Crash_Course_in_UML_State_Machines.pdf, "CC"
below) and the QP/C++ requirements and design pages (state-machine.com/qpcpp). Agent-drafted;
reviewed against those sources.

## Terms

- **Event:** something significant that happened, with its parameters: a command received, a
  sensor fact that changes what the system should do, a timeout, a reply. A signal names it; the
  event carries the data. An event is immutable once posted, and the sender never touches it again.
  An event is not a function call in disguise and not a getter ("give me your pose" is a request
  event with a reply event, never a read of another object's data).
- **State:** a period in which the system reacts to events in one way. Its history decides how the
  next event is handled: what actions run and which transition, if any, is taken (a transition is
  itself part of that reaction). Two situations that react to every event the same way are one
  state.
- **Extended state variable:** data a state machine keeps besides its state: quantities that guards
  compare against or actions use (counts, poses, the latest measurements, a speed limit). Never a
  stand-in for a state (rule 2).
- **Hierarchical state machine:** states nested in superstates. A substate inherits every reaction
  of its superstates and defines only how it differs ("programming by difference", CC 2.2).
- **Active object:** one HSM plus its own event queue and its own thread of control (a priority
  under a QP kernel). The AO takes one event at a time from its queue and dispatches it to its HSM;
  that step runs to completion before the next event is taken. AOs share no data: they post and
  publish events to each other, and that is all.
- **Run-to-completion step (RTC):** handling one event from start to end: guards, exit actions,
  transition actions, entry actions, initial transitions. Nothing else runs in that AO meanwhile.

## The rules

1. **The state changes only inside an RTC step.** Every change of state is the reaction to an
   event the AO dispatched, with these exceptions, all inside a step or at start-up:
   - the top-most initial transition (`init()`), once, when the AO starts;
   - initial transitions of a composite state, which complete a transition into it;
   - choice points, which pick a target from guards within the same step.
   QP has no UML completion events. When a state's work finishes inside a step, take the
   transition in that step. Self-post (with `postLIFO`, only to yourself) only when the step cannot
   decide; a plain FIFO self-post lands behind events already queued, so another event may be
   handled first in the "finished" state. Never loop on eventless transitions.
2. **No control flags.** A boolean (or enum) set in one state and tested by guards in other states
   to choose behaviour is a hidden state: make it a state or a substate. Samek: abuse of extended
   state variables and guards is the main way a state machine decays (CC 1.2.5). A sensor fact that
   changes which transitions fire is an event leading to a state, not a variable. Warning signs
   (our rule of thumb, no source): more than about five booleans in one AO, the same guard in
   several states, a variable named `m_resume`, `m_after...`, `m_waiting...`, `m_held`.
3. **Shared behaviour goes up the hierarchy.** A reaction shared by several states belongs in their
   superstate; a substate overrides it only where it differs. Never copy a handler into siblings.
4. **Use the construct made for the job:**
   - come back to where you were: a history pseudostate (shallow or deep), not a `resume` flag;
   - an event the current state cannot handle yet: defer it and recall it on the way out, not a
     flag that remembers it. Defer queues are sized, and recalled or flushed on exit;
   - a time limit: arm the time event in entry, disarm it in exit. A timeout can already sit in the
     queue when exit disarms it (QP calls it stale): every timeout handler checks that. Arming an
     armed timer is an assertion failure;
   - every state that waits for something outside has a timeout, or a documented reason it waits
     forever (an idle state waiting for a command).
5. **Guards decide; they never act.** A guard reads only the event and extended state variables:
   no side effects, no hardware registers, no other object's data (a guard reading a register is
   polling in disguise). Guards on one trigger do not overlap; when several apply, write one choice
   point, and every choice point has an `else`.
6. **Run to completion, and keep the step short.** No blocking calls, no waiting loops, no polling
   in actions. A long job is split into steps driven by events (a time event, a driver's done
   event). The longest step sets how quickly the AO answers anything.
7. **Separate concerns go in separate AOs, or in orthogonal components.** Two independent concerns
   in one AO are not multiplied into combined states. An orthogonal component is a plain HSM
   (`QHsm`/`QMsm`, no queue of its own) owned by the AO, which dispatches events to it in its own
   step; a component never dispatches into its owner.
8. **A mode that changes what the system may do is a state, not a variable.** A mode that cuts
   across the whole machine (live and test) and changes which transitions fire is a top-level
   split: two superstates, the larger behaviour under one and only what the other allows under the
   second, or an orthogonal component that grants and withholds. A mode variable may only scale
   quantities (a speed limit, a gain, a report rate). The mode is a state in one owner AO only. The
   others get a settings event (rule 13) carrying values (a speed cap, a log level, a report rate),
   not the mode's name, and keep them as extended state variables, set in an internal transition. A
   receiver needs states of its own only if the values would change which transitions fire in more
   than one place.
9. **Post or publish:**
   - **post** when there is one logical recipient the sender should know: a request, a command
     for one AO, a reply. A reply goes to the requester named in the request event (a pointer or
     an id), so the replier never names its clients;
   - **publish** when the sender should not know who reacts: a fact several AOs may care about
     (battery level, contact made, link up). QP delivers it to subscribers highest priority first;
   - never publish a request, and never post the same fact to a list of AOs by hand.
10. **When to make an event:** for every occurrence some AO must react to: a command, a sensor
    fact that changes behaviour (not every sample: a sample is data in a periodic event), a timeout,
    a reply. Not for something the AO learns in its own step, and not to call into another AO
    synchronously. Signals are named as facts (`BUMPED`, `PHOTO_TAKEN`) or requests
    (`TAKE_PHOTO_REQ`), never as the target's state (`GO_HOMING`).
11. **When to make a state:** when some event must be handled differently from now on (rule 2).
    Not for a quantity (a count, a level: an extended state variable and a guard) and not for a
    step of a computation that never waits for an event.
12. **Commands from outside (a serial link, Wi-Fi, a page):**
    - one AO owns the link: its driver or interrupt only buffers bytes and posts that AO one event;
      the AO parses the bytes into typed events;
    - a closed table maps each command name to its signal, its event type and post or publish;
      the target is decided in code, never named in the command. Unknown commands are answered with
      an error. No command names a state to go to, an AO, or a signal (no "go to state S", no
      generic "post X to Y"): the receiving AO decides what the command means in the state it is in;
    - every command is answered, by the AO that handled it, through the link AO;
    - test and bench tools use the same commands as the product. A command that only a test uses is
      allowed, and is named as such.
13. **Configuration or event.** A command that sets one value inside one AO (a register, a gain, a
    calibration) is handled in that AO's action: an internal transition, accepted or declined
    according to the state (no gain change while driving). A command whose effect spans several AOs
    or boards (switching the robot between live and test) is a request to the one owner of that
    mode (rule 8). The owner changes state, then tells the others by publishing the result; where
    the others must confirm before the change counts (another board), the owner waits for their
    answers with a timeout and reports the outcome. A receiver that resets on its own comes up with
    the safe values, and the owner sends the settings again each time that receiver's link comes up.
14. **Doing something and returning to where you were.**
    - Something instant: an internal transition (no exit, no entry, the state is kept).
    - Something that takes time but does not change how other events are handled: stay in the
      state, post the request, and handle the reply and its timeout as internal transitions.
    - Something that does change how events are handled meanwhile: a substate (or a state outside
      and a history pseudostate to return to). Never a flag that says "after this, go back".
15. **No conditional compilation in behaviour.** `#if` never selects states, transitions, guards
    or actions. Build options select only the port: real hardware or emulation, which drivers link.
    The state machines are the same in every build. Build-wide instrumentation (QS tracing,
    assertions) may use `#if` and must not change behaviour. Behaviour that differs at runtime is
    a state or a mode (rule 8), set by an event.
16. **Unexpected events are seen.** QP's top state ignores unhandled events silently. Each AO has
    one application superstate that logs (or, in a test build, asserts on) events no state handled.
17. **Resources, sized for the worst case:** event pools and queues sized for the worst burst
    (running out is an assertion failure, not an error to recover from); a plain post asserts on
    a full queue, and a post with a margin (`POST_X`) is used only where losing the event is
    handled. Never keep a pointer to the current event after its step: copy the data or defer the
    event. Every assertion ends in one handler that puts the machine in a safe state (motors off).
18. **Priorities:** each AO has a unique priority, set by how quickly it must answer (its deadline),
    not by how important it is. Interrupt handlers and drivers only post or publish; nothing calls
    `dispatch()` from inside a step. AOs are not stopped at runtime.
19. **Names, diagrams and tests.** States are named as conditions (`Docked`, `Homing`); the
    diagram (Mermaid `stateDiagram-v2`, `design.md`) and the code use the same names. Every
    transition has a test that drives it with events and checks what the AO sends out (QUTest or
    the project's simulator), never by reading the AO's internals.
