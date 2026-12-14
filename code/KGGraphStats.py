#!/usr/bin/env python3
"""Collect aggregate counts from a finalized Neo4j graph."""
import argparse
import json
import os
from pathlib import Path
import tempfile

COUNTS_QUERY = """
CALL {
    MATCH (n)
    RETURN count(n) AS nodes,
           count(CASE WHEN NOT EXISTS { MATCH (n)--() } THEN 1 END) AS isolated_nodes
}
CALL {
    MATCH ()-[r]->()
    RETURN count(r) AS relationships
}
RETURN nodes, isolated_nodes, relationships
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graph', required=True, choices=('IRN', 'KITI', 'KITIw'))
    parser.add_argument('--version', required=True, help='Version or identifier of the measured graph')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--database', default='neo4j')
    parser.add_argument('--uri', default='bolt://localhost:7687')
    parser.add_argument('--user', default='neo4j')
    args = parser.parse_args()
    if not args.version.strip():
        parser.error('--version debe identificar el grafo medido')
    password = os.getenv('PWDNEO4J')
    if not password:
        parser.exit(1, 'Error: falta PWDNEO4J\n')
    try:
        from neo4j import GraphDatabase
        from neo4j.exceptions import DriverError, Neo4jError
    except ImportError:
        parser.exit(1, 'Error: se requiere el paquete neo4j\n')

    temporary = None
    try:
        with GraphDatabase.driver(args.uri, auth=(args.user, password)) as driver:
            with driver.session(database=args.database) as session:
                counts = session.execute_read(
                    lambda tx: tx.run(COUNTS_QUERY).single(strict=True).data()
                )
        if counts['nodes'] == 0:
            raise ValueError('el grafo está vacío')
        payload = {'graph': args.graph, 'version': args.version, **counts}
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=args.output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2)
            stream.write('\n')
        temporary.replace(args.output)
    except (OSError, ValueError, DriverError, Neo4jError) as exc:
        parser.exit(1, f'Error: {exc}\n')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
