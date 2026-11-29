"""Entry point shared by development and the frozen backend."""
import sys

if __name__ == '__main__':
    if '--startup-task' in sys.argv:
        # Short-lived helper call of the Store app; must not start the server.
        from src.backend.startup_task import main as startup_task
        sys.exit(startup_task(sys.argv))
    from src.backend.server import main
    main()
