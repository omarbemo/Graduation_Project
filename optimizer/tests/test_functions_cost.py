import pytest

from optimizer.functions_cost import monthly_cost, vm_load_cost
from optimizer.prices import FunctionPrices

PRICES = FunctionPrices(gb_second=0.000026, execution=0.0000004)


def test_the_free_amounts_are_subtracted():
    assert monthly_cost(100_000, 250_000, PRICES) == 0
    assert monthly_cost(200_000, 1_250_000, PRICES) == 3.0      # 2.60 and 0.40
    assert monthly_cost(10, 10, PRICES) == 0                    # never below nothing


def test_the_same_figures_as_the_original_estimator():
    cheap, expensive = vm_load_cost(20, 30, 4, 2048, PRICES)
    assert (round(140.16 - expensive, 2), round(140.16 - cheap, 2)) == (-132.55, 60.24)


def test_a_nearly_idle_vm_still_pays_for_one_instance():
    assert vm_load_cost(2, 6, 4, 512, PRICES) == (0, 32.52)


def test_exactly_one_instance_is_not_rounded_up_to_two():
    assert vm_load_cost(2, 6.25, 4, 512, PRICES) == vm_load_cost(2, 6, 4, 512, PRICES)


def test_a_float_error_does_not_add_an_instance():
    # 7 / 100 * 100 is 7.000000000000001: seven instances, not eight.
    assert vm_load_cost(2, 7, 100, 2048, PRICES) == vm_load_cost(2, 6.9, 100, 2048, PRICES)


@pytest.mark.parametrize("memory_mb", [512, 2048, 4096])
def test_the_cheap_case_is_never_the_dearer_one(memory_mb):
    cheap, expensive = vm_load_cost(10, 10, 4, memory_mb, PRICES)
    assert cheap <= expensive
