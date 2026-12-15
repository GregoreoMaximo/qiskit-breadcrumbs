"""Pass factories used by the HoareOptimizer replay examples."""

from qiskit.transpiler import PassManager
from qiskit.transpiler.passes import HoareOptimizer


def build_pass_manager():
    return PassManager([HoareOptimizer()])


def small_cache():
    return PassManager([HoareOptimizer(size=3)])


def cache_disabled():
    return PassManager([HoareOptimizer(size=1)])
