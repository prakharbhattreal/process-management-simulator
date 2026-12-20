from __future__ import annotations

from typing import Any
from dotenv import load_dotenv
import os
import mysql.connector

load_dotenv()

# Algorithms that can interrupt a running process. Stored in Simulation.Is_Preemptive
# so runs can be filtered/compared in SQL without parsing the algorithm name.
PREEMPTIVE_ALGORITHMS = {"ROUND ROBIN", "PREEMPTIVE PRIORITY", "SRTF"}


def _connect():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        port=int(os.getenv("DB_PORT", "3306"))
    )


def init_database() -> None:
    """
    Database tables are created from schema.sql (fresh install) or
    migration_v2.sql (existing database) in MySQL Workbench.
    Nothing needs to be created here.
    """
    connection = _connect()
    connection.close()


def save_simulation(result: dict[str, Any]) -> int:
    connection = _connect()
    cursor = connection.cursor()

    try:
        # Insert simulation
        cursor.execute(
            """
            INSERT INTO Simulation
                (
                    Algorithm,
                    Is_Preemptive,
                    Time_Quantum,
                    Process_Count,
                    Avg_Waiting_Time,
                    Avg_Turnaround_Time
                )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                result["algorithm"],
                result["algorithm"] in PREEMPTIVE_ALGORITHMS,
                result["time_quantum"],
                len(result["metrics"]),
                result["avg_waiting"],
                result["avg_turnaround"],
            ),
        )

        # Get the newly created Simulation_ID
        simulation_id = cursor.lastrowid

        if simulation_id is None:
            raise RuntimeError("Failed to create simulation record.")

        # Response time = first time on the CPU minus arrival.
        # Segments are chronological, so the first one seen per process is its first run.
        first_start: dict[str, int] = {}
        for segment in result["segments"]:
            if segment["process_id"] != "IDLE":
                first_start.setdefault(segment["process_id"], segment["start"])

        # Insert processes (one row per process per simulation)
        for metric in result["metrics"]:
            cursor.execute(
                """
                INSERT INTO Process
                    (
                        Simulation_ID,
                        Process_ID,
                        Process_Name,
                        Arrival_Time,
                        Burst_Time,
                        Priority,
                        Status,
                        Completion_Time,
                        Waiting_Time,
                        Turnaround_Time,
                        Response_Time
                    )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    simulation_id,
                    metric["id"],
                    metric["name"],
                    metric["arrival"],
                    metric["burst"],
                    metric["priority"],
                    metric["status"],
                    metric["completion"],
                    metric["waiting"],
                    metric["turnaround"],
                    first_start.get(metric["id"], metric["arrival"]) - metric["arrival"],
                ),
            )

        # Insert execution segments (a preempted process has several)
        for segment in result["segments"]:
            if segment["process_id"] == "IDLE":
                continue

            cursor.execute(
                """
                INSERT INTO Execution
                    (
                        Simulation_ID,
                        Process_ID,
                        Start_Time,
                        End_Time
                    )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    simulation_id,
                    segment["process_id"],
                    segment["start"],
                    segment["end"],
                ),
            )

        connection.commit()

        return int(simulation_id)

    except Exception:
        connection.rollback()
        raise

    finally:
        cursor.close()
        connection.close()


def get_simulations(limit: int = 100) -> list[dict[str, Any]]:
    connection = _connect()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT
                Simulation_ID AS id,
                Algorithm AS algorithm,
                Is_Preemptive AS is_preemptive,
                Time_Quantum AS time_quantum,
                Process_Count AS process_count,
                Avg_Waiting_Time AS avg_waiting,
                Avg_Turnaround_Time AS avg_turnaround,
                Created_At AS created_at
            FROM Simulation
            ORDER BY Simulation_ID DESC
            LIMIT %s
            """,
            (limit,),
        )

        rows = cursor.fetchall()

        # Convert MySQL rows to normal dictionaries
        return [dict(row) for row in rows] # type: ignore

    finally:
        cursor.close()
        connection.close()


def get_simulation_detail(
    simulation_id: int
) -> dict[str, Any] | None:

    connection = _connect()
    cursor = connection.cursor(dictionary=True)

    try:
        # Get simulation information
        cursor.execute(
            """
            SELECT
                Simulation_ID AS id,
                Algorithm AS algorithm,
                Is_Preemptive AS is_preemptive,
                Time_Quantum AS time_quantum,
                Process_Count AS process_count,
                Avg_Waiting_Time AS avg_waiting,
                Avg_Turnaround_Time AS avg_turnaround,
                Created_At AS created_at
            FROM Simulation
            WHERE Simulation_ID = %s
            """,
            (simulation_id,),
        )

        simulation_row = cursor.fetchone()

        if simulation_row is None:
            return None

        # Convert the returned row to a normal dictionary
        simulation = dict(simulation_row) # type: ignore

        # Get execution details (join on BOTH keys: Process_ID is only unique per simulation)
        cursor.execute(
            """
            SELECT
                e.Process_ID AS process_id,
                p.Process_Name AS name,
                e.Start_Time AS start,
                e.End_Time AS end
            FROM Execution e
            LEFT JOIN Process p
                ON p.Simulation_ID = e.Simulation_ID
               AND p.Process_ID = e.Process_ID
            WHERE e.Simulation_ID = %s
            ORDER BY e.Execution_ID
            """,
            (simulation_id,),
        )

        execution_rows = cursor.fetchall()

        # Convert MySQL rows to normal dictionaries
        executions = [dict(row) for row in execution_rows] # type: ignore

        # Get the per-process results of this run
        cursor.execute(
            """
            SELECT
                Process_ID AS id,
                Process_Name AS name,
                Arrival_Time AS arrival,
                Burst_Time AS burst,
                Priority AS priority,
                Completion_Time AS completion,
                Waiting_Time AS waiting,
                Turnaround_Time AS turnaround,
                Response_Time AS response
            FROM Process
            WHERE Simulation_ID = %s
            ORDER BY Arrival_Time, Process_ID
            """,
            (simulation_id,),
        )

        processes = [dict(row) for row in cursor.fetchall()] # type: ignore

        return {
            "simulation": simulation,
            "executions": executions,
            "processes": processes,
        }

    finally:
        cursor.close()
        connection.close()


def delete_simulation(simulation_id: int) -> bool:
    """Delete one saved run. Its Process and Execution rows go with it (ON DELETE CASCADE)."""
    connection = _connect()
    cursor = connection.cursor()

    try:
        cursor.execute(
            "DELETE FROM Simulation WHERE Simulation_ID = %s",
            (simulation_id,),
        )
        deleted = cursor.rowcount > 0
        connection.commit()
        return deleted

    except Exception:
        connection.rollback()
        raise

    finally:
        cursor.close()
        connection.close()


def delete_all_simulations() -> int:
    """Delete every saved run (and, by cascade, all Process and Execution rows)."""
    connection = _connect()
    cursor = connection.cursor()

    try:
        cursor.execute("DELETE FROM Simulation")
        deleted = cursor.rowcount
        connection.commit()
        return int(deleted)

    except Exception:
        connection.rollback()
        raise

    finally:
        cursor.close()
        connection.close()
