"""
Data coverage analysis for query cache expansion.

This module analyzes fetched data from database queries to determine
the actual coverage (value ranges, distinct values) for each column.
This information is used to expand cache predicates to reflect the
broader coverage of the fetched data.
"""

from typing import Dict, Any, Set, Optional, Union
import pandas as pd
from dataclasses import dataclass, field


@dataclass
class ColumnStatistics:
    """Statistics for a single column from fetched data."""
    column_name: str
    data_type: str  # 'int', 'float', 'str'

    # For numeric columns
    min_value: Optional[Union[int, float]] = None
    max_value: Optional[Union[int, float]] = None

    # For string columns
    distinct_values: Optional[Set[str]] = None
    distinct_count: int = 0

    # Metadata
    null_count: int = 0
    total_count: int = 0

    def __repr__(self):
        if self.data_type in ['int', 'float']:
            return f"ColumnStatistics({self.column_name}: [{self.min_value}, {self.max_value}], nulls={self.null_count})"
        else:
            return f"ColumnStatistics({self.column_name}: {self.distinct_count} distinct, nulls={self.null_count})"


@dataclass
class DataCoverage:
    """Complete coverage information for fetched data."""
    table_name: str
    column_stats: Dict[str, ColumnStatistics] = field(default_factory=dict)
    row_count: int = 0

    def __repr__(self):
        return f"DataCoverage(table={self.table_name}, rows={self.row_count}, columns={len(self.column_stats)})"


class DataAnalyzer:
    """Analyzes fetched data to compute coverage statistics."""

    def __init__(self, max_distinct_values: int = 100):
        """
        Initialize the data analyzer.

        Args:
            max_distinct_values: Maximum number of distinct string values to track.
                                 If exceeded, we won't store individual values (too memory intensive).
        """
        self.max_distinct_values = max_distinct_values

    def analyze_dataframe(self, df: pd.DataFrame, table_name: str) -> DataCoverage:
        """
        Analyze a pandas DataFrame to extract coverage statistics.

        Args:
            df: The fetched data as a DataFrame
            table_name: Name of the table this data came from

        Returns:
            DataCoverage object with statistics for all columns
        """
        column_stats = {}

        for col_name in df.columns:
            col_data = df[col_name]
            stats = self._analyze_column(col_name, col_data)
            column_stats[col_name] = stats

        return DataCoverage(
            table_name=table_name,
            column_stats=column_stats,
            row_count=len(df)
        )

    def _analyze_column(self, col_name: str, col_data: pd.Series) -> ColumnStatistics:
        """
        Analyze a single column to extract statistics.

        Args:
            col_name: Name of the column
            col_data: Pandas Series containing the column data

        Returns:
            ColumnStatistics with computed statistics
        """
        null_count = int(col_data.isnull().sum())
        total_count = len(col_data)
        non_null_data = col_data.dropna()

        # Handle empty column
        if len(non_null_data) == 0:
            return ColumnStatistics(
                column_name=col_name,
                data_type='unknown',
                null_count=null_count,
                total_count=total_count
            )

        # Infer data type and compute appropriate statistics
        if pd.api.types.is_integer_dtype(non_null_data):
            data_type = 'int'
            min_val = int(non_null_data.min())
            max_val = int(non_null_data.max())
            return ColumnStatistics(
                column_name=col_name,
                data_type=data_type,
                min_value=min_val,
                max_value=max_val,
                null_count=null_count,
                total_count=total_count
            )

        elif pd.api.types.is_float_dtype(non_null_data):
            data_type = 'float'
            min_val = float(non_null_data.min())
            max_val = float(non_null_data.max())
            return ColumnStatistics(
                column_name=col_name,
                data_type=data_type,
                min_value=min_val,
                max_value=max_val,
                null_count=null_count,
                total_count=total_count
            )

        else:  # String/object type
            data_type = 'str'
            distinct_vals = set(non_null_data.astype(str).unique())
            distinct_count = len(distinct_vals)

            # Only track distinct values if count is reasonable
            if distinct_count <= self.max_distinct_values:
                return ColumnStatistics(
                    column_name=col_name,
                    data_type=data_type,
                    distinct_values=distinct_vals,
                    distinct_count=distinct_count,
                    null_count=null_count,
                    total_count=total_count
                )
            else:
                # Too many distinct values, don't store them individually
                return ColumnStatistics(
                    column_name=col_name,
                    data_type=data_type,
                    distinct_count=distinct_count,
                    null_count=null_count,
                    total_count=total_count
                )
