"""The operation state machine never offers a second dispatch for a possibly committed write."""
from itertools import product
from unittest import TestCase, main

from gateway.workflows.lifecycle import (
    POSSIBLY_COMMITTED, TERMINAL, TRANSITIONS, Event, IllegalTransition, State, advance, cancellation_effect)


class LifecycleTests(TestCase):
    def test_only_a_prepared_operation_can_be_claimed_for_dispatch(self):
        sources = {state for (state, event) in TRANSITIONS if event is Event.DISPATCH_CLAIMED}
        self.assertEqual(sources, {State.PREPARED})

    def test_possibly_committed_states_never_return_to_prepared(self):
        # NOT_SENT is the only way back and it is only valid while the connector still holds the request.
        reopening = {(state, event) for (state, event), target in TRANSITIONS.items() if target is State.PREPARED}
        self.assertEqual(reopening, {(State.DISPATCHING, Event.NOT_SENT)})
        for state in POSSIBLY_COMMITTED - {State.DISPATCHING}:
            for event in Event:
                if (state, event) in TRANSITIONS:
                    self.assertIsNot(TRANSITIONS[(state, event)], State.PREPARED)

    def test_terminal_states_accept_no_events(self):
        for state, event in product(TERMINAL, Event):
            with self.subTest(state=state, event=event):
                with self.assertRaises(IllegalTransition):
                    advance(state, event)

    def test_crash_during_dispatch_becomes_unknown_not_failed(self):
        self.assertIs(advance(State.DISPATCHING, Event.LEASE_EXPIRED), State.UNKNOWN)
        self.assertIs(advance(State.DISPATCHING, Event.OUTCOME_AMBIGUOUS), State.UNKNOWN)

    def test_absence_after_reported_success_escalates(self):
        self.assertIs(advance(State.AWAITING_VERIFICATION, Event.CONFIRMED_ABSENT), State.ESCALATED)
        self.assertIs(advance(State.UNKNOWN, Event.CONFIRMED_ABSENT), State.FAILED)

    def test_escalated_work_still_verifies_and_only_an_operator_can_close_it_otherwise(self):
        self.assertIs(advance(State.ESCALATED, Event.VERIFIED), State.VERIFIED)
        self.assertIs(advance(State.ESCALATED, Event.OPERATOR_CONFIRMED_ABSENT), State.FAILED)
        for event in (Event.CONFIRMED_ABSENT, Event.ATTEMPTS_EXHAUSTED, Event.DISPATCH_CLAIMED):
            with self.assertRaises(IllegalTransition):
                advance(State.ESCALATED, event)

    def test_cancellation_never_claims_to_reverse_an_effect(self):
        self.assertEqual(cancellation_effect(State.PREPARED), "aborted")
        for state in POSSIBLY_COMMITTED:
            self.assertEqual(cancellation_effect(state), "recorded_reconciliation_continues")
        for state in TERMINAL:
            self.assertEqual(cancellation_effect(state), "already_terminal")
        with self.assertRaises(IllegalTransition):
            advance(State.DISPATCHING, Event.CANCELLED)

    def test_every_non_terminal_state_has_a_path_to_a_terminal_state(self):
        for start in set(State) - TERMINAL:
            seen, frontier = {start}, [start]
            while frontier:
                current = frontier.pop()
                for (source, _), target in TRANSITIONS.items():
                    if source is current and target not in seen:
                        seen.add(target)
                        frontier.append(target)
            self.assertTrue(seen & TERMINAL, start)


if __name__ == "__main__":
    main()
