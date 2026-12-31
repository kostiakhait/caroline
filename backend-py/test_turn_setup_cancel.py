"""The turn's early calls (rung advice, tier advice, the complexity call) are started at once and awaited later: a turn
stopped or failed in between leaves none of them running, and billed (2026-12-31). Run: python -m pytest test_turn_setup_cancel.py -q"""

import asyncio

import pytest

from app import small_model_engine as e


def test_a_failure_while_waiting_cancels_the_early_calls_still_running():
    async def main():
        slow = asyncio.ensure_future(asyncio.sleep(30))
        done = asyncio.ensure_future(asyncio.sleep(0, result=1))
        await done

        async def spec():
            raise RuntimeError("no funds")

        with pytest.raises(RuntimeError):
            await e._await_cancelling(asyncio.ensure_future(spec()), [slow, done, None])
        await asyncio.sleep(0)
        return slow.cancelled(), done.result()

    assert asyncio.run(main()) == (True, 1)


def test_a_stopped_turn_cancels_them_and_what_it_was_waiting_for():
    async def main():
        advice = asyncio.ensure_future(asyncio.sleep(30))
        spec = asyncio.ensure_future(asyncio.sleep(30))
        turn = asyncio.ensure_future(e._await_cancelling(spec, [advice]))
        await asyncio.sleep(0)
        turn.cancel()                                # the person pressed Stop
        with pytest.raises(asyncio.CancelledError):
            await turn
        return advice.cancelled(), spec.cancelled()

    assert asyncio.run(main()) == (True, True)


def test_an_answer_leaves_the_others_running():
    async def main():
        advice = asyncio.ensure_future(asyncio.sleep(0.05, result="advice"))
        got = await e._await_cancelling(asyncio.ensure_future(asyncio.sleep(0, result="spec")), [advice])
        return got, await advice

    assert asyncio.run(main()) == ("spec", "advice")
