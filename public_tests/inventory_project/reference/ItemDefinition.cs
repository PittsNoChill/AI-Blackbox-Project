using System;

namespace Crafting.Core
{
    public sealed class ItemDefinition
    {
        public ItemDefinition(string id, string displayName, int maxStack = ItemContainer.DefaultMaxStack)
        {
            if (string.IsNullOrEmpty(id)) throw new ArgumentException("Item id must not be empty.", nameof(id));
            if (maxStack < 1) throw new ArgumentOutOfRangeException(nameof(maxStack));
            Id = id;
            DisplayName = displayName;
            MaxStack = maxStack;
        }

        public string Id { get; }
        public string DisplayName { get; }
        public int MaxStack { get; }
    }
}
