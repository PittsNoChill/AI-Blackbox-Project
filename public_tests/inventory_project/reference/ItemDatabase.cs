using System;
using System.Collections.Generic;

namespace Crafting.Core
{
    public sealed class ItemDatabase
    {
        readonly Dictionary<string, ItemDefinition> _items = new Dictionary<string, ItemDefinition>(StringComparer.Ordinal);

        public int Count => _items.Count;

        public void Register(ItemDefinition item)
        {
            if (item == null) throw new ArgumentNullException(nameof(item));
            if (_items.ContainsKey(item.Id)) throw new InvalidOperationException("Duplicate item id: " + item.Id);
            _items.Add(item.Id, item);
        }

        public ItemDefinition Get(string id)
        {
            if (id != null && _items.TryGetValue(id, out var item)) return item;
            throw new KeyNotFoundException("Unknown item id: " + id);
        }

        public bool TryGet(string id, out ItemDefinition item)
        {
            item = null;
            return id != null && _items.TryGetValue(id, out item);
        }
    }
}
