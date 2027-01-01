import multiprocessing

from think_time_estimator.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()   # required for `mine --workers` in a Windows exe
    raise SystemExit(main())
