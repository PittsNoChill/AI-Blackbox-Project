using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace Crafting.Core
{
    public class ItemContainer
    {
        public const int DefaultMaxStack = 64;

        readonly ItemStack[] _slots;

        public event Action<int> SlotChanged;

        public ItemContainer(int slotCount)
        {
            if (slotCount < 1) throw new ArgumentOutOfRangeException(nameof(slotCount));
            _slots = new ItemStack[slotCount];
        }

        public int SlotCount => _slots.Length;

        public int FreeSlots
        {
            get
            {
                int free = 0;
                for (int i = 0; i < _slots.Length; i++)
                    if (_slots[i] == null) free++;
                return free;
            }
        }

        public bool IsEmpty => FreeSlots == _slots.Length;

        public ItemStack GetSlot(int index)
        {
            CheckIndex(index);
            return _slots[index];
        }

        public int Add(ItemDefinition item, int count)
        {
            if (item == null) throw new ArgumentNullException(nameof(item));
            if (count < 1) throw new ArgumentOutOfRangeException(nameof(count));

            int left = count;
            for (int i = 0; i < _slots.Length && left > 0; i++)
            {
                var stack = _slots[i];
                if (stack == null || stack.Item.Id != item.Id) continue;
                int put = Math.Min(left, stack.Item.MaxStack - stack.Count);
                if (put <= 0) continue;
                stack.Count += put;
                left -= put;
                Raise(i);
            }
            for (int i = 0; i < _slots.Length && left > 0; i++)
            {
                if (_slots[i] != null) continue;
                int put = Math.Min(left, item.MaxStack);
                _slots[i] = new ItemStack(item, put);
                left -= put;
                Raise(i);
            }
            return left;
        }

        public int Remove(string itemId, int count)
        {
            if (itemId == null) throw new ArgumentNullException(nameof(itemId));
            if (count < 1) throw new ArgumentOutOfRangeException(nameof(count));

            int left = count;
            for (int i = _slots.Length - 1; i >= 0 && left > 0; i--)
            {
                var stack = _slots[i];
                if (stack == null || stack.Item.Id != itemId) continue;
                int take = Math.Min(left, stack.Count);
                stack.Count -= take;
                left -= take;
                if (stack.Count == 0) _slots[i] = null;
                Raise(i);
            }
            return count - left;
        }

        public int CountOf(string itemId)
        {
            if (itemId == null) throw new ArgumentNullException(nameof(itemId));
            int total = 0;
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack != null && stack.Item.Id == itemId) total += stack.Count;
            }
            return total;
        }

        public bool Has(string itemId, int count) => CountOf(itemId) >= count;

        public int SpaceFor(ItemDefinition item)
        {
            if (item == null) throw new ArgumentNullException(nameof(item));
            int space = 0;
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack == null) space += item.MaxStack;
                else if (stack.Item.Id == item.Id) space += Math.Max(0, stack.Item.MaxStack - stack.Count);
            }
            return space;
        }

        public void Sort()
        {
            var defs = new List<ItemDefinition>();
            var totals = new List<int>();
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack == null) continue;
                int at = -1;
                for (int j = 0; j < defs.Count; j++)
                    if (defs[j].Id == stack.Item.Id) { at = j; break; }
                if (at < 0) { defs.Add(stack.Item); totals.Add(stack.Count); }
                else totals[at] += stack.Count;
            }

            var keys = new string[defs.Count];
            var order = new int[defs.Count];
            for (int j = 0; j < defs.Count; j++) { keys[j] = defs[j].Id; order[j] = j; }
            Array.Sort(keys, order, StringComparer.Ordinal);

            var layout = new ItemStack[_slots.Length];
            int w = 0;
            for (int k = 0; k < order.Length; k++)
            {
                var def = defs[order[k]];
                int remaining = totals[order[k]];
                while (remaining > 0 && w < layout.Length)
                {
                    int put = Math.Min(remaining, def.MaxStack);
                    layout[w++] = new ItemStack(def, put);
                    remaining -= put;
                }
            }

            for (int i = 0; i < _slots.Length; i++)
            {
                bool changed = !SameContents(_slots[i], layout[i]);
                _slots[i] = layout[i];
                if (changed) Raise(i);
            }
        }

        public void Clear()
        {
            for (int i = 0; i < _slots.Length; i++)
            {
                if (_slots[i] == null) continue;
                _slots[i] = null;
                Raise(i);
            }
        }

        public int TransferTo(ItemContainer target, int slotIndex)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            CheckIndex(slotIndex);
            var stack = _slots[slotIndex];
            if (stack == null || target == this) return 0;

            int left = target.Add(stack.Item, stack.Count);
            int moved = stack.Count - left;
            if (moved == 0) return 0;
            stack.Count = left;
            if (left == 0) _slots[slotIndex] = null;
            Raise(slotIndex);
            return moved;
        }

        public string Save()
        {
            var sb = new StringBuilder();
            for (int i = 0; i < _slots.Length; i++)
            {
                if (i > 0) sb.Append('\n');
                var stack = _slots[i];
                if (stack == null) sb.Append('-');
                else sb.Append(stack.Item.Id).Append(':').Append(stack.Count.ToString(CultureInfo.InvariantCulture));
            }
            return sb.ToString();
        }

        public static ItemContainer Load(string data, Func<string, ItemDefinition> lookup)
        {
            if (data == null) throw new ArgumentNullException(nameof(data));
            if (lookup == null) throw new ArgumentNullException(nameof(lookup));

            var lines = data.Split('\n');
            var container = new ItemContainer(lines.Length);
            for (int i = 0; i < lines.Length; i++)
            {
                string line = lines[i];
                if (line == "-") continue;

                int colon = line.IndexOf(':');
                if (colon <= 0) throw new FormatException("Line " + (i + 1) + ": expected itemId:count.");
                string id = line.Substring(0, colon);
                if (!int.TryParse(line.Substring(colon + 1), NumberStyles.None, CultureInfo.InvariantCulture, out int count) || count < 1)
                    throw new FormatException("Line " + (i + 1) + ": bad count.");

                var item = lookup(id);
                if (item == null) throw new KeyNotFoundException("Unknown item id: " + id);
                if (count > item.MaxStack) throw new FormatException("Line " + (i + 1) + ": count above the item's limit.");
                container._slots[i] = new ItemStack(item, count);
            }
            return container;
        }

        public string[] DistinctItemIds()
        {
            var ids = new List<string>();
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack != null && !ids.Contains(stack.Item.Id)) ids.Add(stack.Item.Id);
            }
            var result = ids.ToArray();
            Array.Sort(result, StringComparer.Ordinal);
            return result;
        }

        public ItemContainer Clone()
        {
            var copy = new ItemContainer(_slots.Length);
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack != null) copy._slots[i] = new ItemStack(stack.Item, stack.Count);
            }
            return copy;
        }

        public int Compact()
        {
            int moved = 0;
            int w = 0;
            for (int i = 0; i < _slots.Length; i++)
            {
                var stack = _slots[i];
                if (stack == null) continue;
                if (i != w)
                {
                    _slots[w] = stack;
                    _slots[i] = null;
                    moved++;
                    Raise(w);
                    Raise(i);
                }
                w++;
            }
            return moved;
        }

        static bool SameContents(ItemStack a, ItemStack b)
        {
            if (a == null || b == null) return a == b;
            return a.Item.Id == b.Item.Id && a.Count == b.Count;
        }

        void CheckIndex(int index)
        {
            if (index < 0 || index >= _slots.Length) throw new ArgumentOutOfRangeException(nameof(index));
        }

        void Raise(int index) => SlotChanged?.Invoke(index);
    }
}
