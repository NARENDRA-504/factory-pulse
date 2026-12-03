"""Build a small, inspectable JSON index from the single FactoryPulse document."""
from src.knowledge import ingest

if __name__ == '__main__':
    print(f'Indexed {ingest()} FactoryPulse knowledge passages. No SQL or secrets were indexed.')
