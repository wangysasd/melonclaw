import { resolvePropValue, type DirectiveDefinition } from "@json-render/core";
import { z } from "zod";

export const calculationDirectives: DirectiveDefinition[] = [
  {
    name: "$lookup",
    schema: z.object({ $lookup: z.unknown(), map: z.record(z.string(), z.number()) }),
    resolve(value, ctx) {
      const raw = value as { $lookup: unknown; map: Record<string, number> };
      const key = resolvePropValue(raw.$lookup, ctx);
      if (typeof key !== "string" || !Object.prototype.hasOwnProperty.call(raw.map, key)
        || !Number.isFinite(raw.map[key])) {
        throw new RangeError("没有对应的数值");
      }
      return raw.map[key];
    },
  },
  {
    name: "$toNumber",
    schema: z.object({ $toNumber: z.unknown() }),
    resolve(value, ctx) {
      const input = resolvePropValue((value as { $toNumber: unknown }).$toNumber, ctx);
      const number = typeof input === "string" && /^[+-]?[0-9]+(?:[.][0-9]+)?$/.test(input)
        ? Number(input) : input;
      if (typeof number !== "number" || !Number.isFinite(number) || Math.abs(number) > Number.MAX_SAFE_INTEGER) {
        throw new RangeError("需要有效的十进制数值");
      }
      return number;
    },
  },
];
