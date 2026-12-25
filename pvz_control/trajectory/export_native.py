"""Keep the old python -m entry point working."""
from pvz_api.trajectory.export_native import export_native, main

if __name__ == "__main__":
    main()
