def main():
    try:
        import ortools
        from ortools.sat.python import cp_model
        version = ortools.__version__
    except ImportError:
        version = 'unavailable'
    return {'solver': version, 'minutes': 4 * 60}
