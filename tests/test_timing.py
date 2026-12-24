from destinies.timing import Stopwatch, elapsed_ms


def test_elapsed_ms_uses_monotonic_clock_and_never_goes_negative() -> None:
    now = [1.0]

    def clock() -> float:
        return now[0]

    assert elapsed_ms(0.5, clock=clock) == 500
    now[0] = 0.2
    assert elapsed_ms(0.5, clock=clock) == 0


def test_stopwatch_measures_from_construction() -> None:
    now = [10.0]

    def clock() -> float:
        return now[0]

    watch = Stopwatch(clock=clock)
    now[0] += 1.25
    assert watch.elapsed_ms() == 1250
