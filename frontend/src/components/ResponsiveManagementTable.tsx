import { Table, type TableColumnType, type TableProps } from "antd";

type Props<Row> = Omit<TableProps<Row>, "columns"> & { columns: TableColumnType<Row>[] };

export function ResponsiveManagementTable<Row extends object>({ columns, className, ...props }: Props<Row>) {
  const labeledColumns = columns.map((column) => ({
    ...column,
    onCell: (row: Row, index?: number) => ({
      ...column.onCell?.(row, index),
      "data-field-label": typeof column.title === "string" ? column.title : undefined,
    }),
  }));

  return <Table<Row> {...props} className={["responsive-management-table", className].filter(Boolean).join(" ")} columns={labeledColumns} />;
}
