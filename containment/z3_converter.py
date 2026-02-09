import sqlglot
from sqlglot import exp
from z3 import *


class SqlToZ3Transformer:
    def __init__(self):
        # Dictionary for storing Z3 variables, ensuring that columns
        # with the same name reuse the same Z3 variable object.
        self.z3_vars = {}

    def get_z3_var(self, col_name, val_type):
        """
        Get or create a Z3 variable for a given column name and inferred value type.
        """
        if col_name not in self.z3_vars:
            if val_type == 'int':
                self.z3_vars[col_name] = Int(col_name)
            elif val_type == 'float':
                self.z3_vars[col_name] = Real(col_name)
            else:
                self.z3_vars[col_name] = String(col_name)
        return self.z3_vars[col_name]

    def to_z3(self, node):
        """
        Recursively traverse a sqlglot AST node and convert it to a Z3 expression.
        """
        if node is None:
            return BoolVal(True)

        # 1. Logical connectives (AND, OR, NOT)
        if isinstance(node, exp.And):
            return And(self.to_z3(node.left), self.to_z3(node.right))

        elif isinstance(node, exp.Or):
            return Or(self.to_z3(node.left), self.to_z3(node.right))

        elif isinstance(node, exp.Not):
            return Not(self.to_z3(node.this))

        elif isinstance(node, exp.Paren):  # Parenthesized expression
            return self.to_z3(node.this)

        # 2. Comparison operators (>, <, =, >=, <=, !=)
        # Typical shape: binary_node(this=column, expression=value)
        if isinstance(node, (exp.GT, exp.LT, exp.EQ, exp.GTE, exp.LTE, exp.NEQ)):
            col_node = node.this
            val_node = node.expression

            # Simple sanity check: make sure left side is a column and right side is a literal
            if not isinstance(col_node, exp.Column) or not isinstance(val_node, exp.Literal):
                # In a real system, you'd handle col > col or val < col and so on
                return BoolVal(False)

            col_name = col_node.name
            val_str = val_node.this

            # Type inference
            if val_node.is_int:
                z3_var = self.get_z3_var(col_name, 'int')
                val = int(val_str)
            elif val_node.is_number:  # float
                z3_var = self.get_z3_var(col_name, 'float')
                val = float(val_str)
            else:  # string
                z3_var = self.get_z3_var(col_name, 'str')
                val = StringVal(val_str)

            # Generate Z3 comparison expression
            if isinstance(node, exp.GT):
                return z3_var > val
            if isinstance(node, exp.LT):
                return z3_var < val
            if isinstance(node, exp.GTE):
                return z3_var >= val
            if isinstance(node, exp.LTE):
                return z3_var <= val
            if isinstance(node, exp.EQ):
                return z3_var == val
            if isinstance(node, exp.NEQ):
                return z3_var != val

        # 3. IN operator (convert to OR over equality checks)
        if isinstance(node, exp.In):
            col_name = node.this.name  # unused but kept for clarity
            # Assume all items in the IN list share the same type
            options = [
                self.to_z3(exp.EQ(this=node.this, expression=opt))
                for opt in node.args['expressions']
            ]
            return Or(*options)

        # Fallback: for unsupported syntax, either return True (ignore constraint)
        # or False (strict constraint). Here we choose True to ignore unsupported parts.
        print(f"Warning: Unsupported SQL syntax: {type(node)}")
        return BoolVal(True)


def parse_sql_to_z3(sql_str, transformer):
    """
    Helper function:
    Parse an SQL string and return (table_name, columns, z3_expr).

    - table_name: name of the table in the FROM clause
    - columns:    a set of column names referenced in the query
    - z3_expr:    a Z3 Boolean expression representing the WHERE condition
    """
    try:
        parsed = sqlglot.parse_one(sql_str)

        # Extract table name
        table_node = parsed.find(exp.Table)
        table_name = table_node.name if table_node else "unknown_table"

        # Extract column names
        # Here we just collect all column references (SELECT, WHERE, etc.)
        # In a more precise system, you might separate SELECT columns from filter columns.
        cols = set()
        for col in parsed.find_all(exp.Column):
            cols.add(col.name)

        # Extract WHERE and convert to Z3
        where_node = parsed.find(exp.Where)
        if where_node:
            z3_expr = transformer.to_z3(where_node.this)
        else:
            # No WHERE clause means a query over the entire table,
            # i.e., minimal restriction / maximal range.
            z3_expr = BoolVal(True)

        return table_name, cols, z3_expr

    except Exception as e:
        print(f"SQL Parse Error: {e}")
        return None, None, None
