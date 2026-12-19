namespace Crafting.Core
{
    public sealed class ItemStack
    {
        public ItemStack(ItemDefinition item, int count)
        {
            Item = item;
            Count = count;
        }

        public ItemDefinition Item { get; }
        public int Count { get; set; }

        public override string ToString() => Item.Id + " x" + Count;
    }
}
