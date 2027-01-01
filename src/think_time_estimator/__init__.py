"""Chess Think-Time Estimator. For practice, bot games and post-game review only."""
from .estimator import EstimateRequest, ThinkEstimate, estimate_think_time, win_prob
from .table import ThinkTimeTable, TableError

__version__ = "1.0.0"
__all__ = ["EstimateRequest", "ThinkEstimate", "estimate_think_time", "win_prob",
           "ThinkTimeTable", "TableError", "__version__"]
