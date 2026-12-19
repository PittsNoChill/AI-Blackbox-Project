// Milestone 3 (after turn 18): rename to ItemContainer, SlotChanged, Sort, Clear, null-id checks,
// TransferTo, SpaceFor. The default limit is referenced symbolically (it changes at turn 22).
using System;
using System.Collections.Generic;
using NUnit.Framework;
using Crafting.Core;

[TestFixture]
public class M3Tests
{
    static int D => ItemContainer.DefaultMaxStack;
    static ItemDefinition Wood => new ItemDefinition("wood", "Wood");
    static ItemDefinition Stone => new ItemDefinition("stone", "Stone");
    static ItemDefinition Sword => new ItemDefinition("sword", "Sword", 1);
    static ItemDefinition Potion => new ItemDefinition("potion", "Potion", 10);

    static void AssertSlot(ItemContainer c, int i, string id, int count)
    {
        var s = c.GetSlot(i);
        if (id == null) { Assert.That(s, Is.Null, "slot " + i + " should be empty"); return; }
        Assert.That(s, Is.Not.Null, "slot " + i + " should hold " + id);
        Assert.That(s.Item.Id, Is.EqualTo(id), "slot " + i + " item");
        Assert.That(s.Count, Is.EqualTo(count), "slot " + i + " count");
    }
    static List<int> Watch(ItemContainer c)
    {
        var seen = new List<int>();
        c.SlotChanged += i => seen.Add(i);
        return seen;
    }

    [Test] public void Renamed_container_works()
    {
        var c = new ItemContainer(2);
        Assert.That(c.SlotCount, Is.EqualTo(2));
        Assert.That(c.Add(Wood, 5), Is.EqualTo(0));
        Assert.That(c.CountOf("wood"), Is.EqualTo(5));
        Assert.That(Crafter.CanCraft(c, new Recipe("r", new[] { new RecipeIngredient("wood", 5) }, Stone, 1)), Is.True);
    }
    [Test] public void Default_item_limit_matches_container_constant()
    {
        Assert.That(Wood.MaxStack, Is.EqualTo(D));
        var c = new ItemContainer(1);
        Assert.That(c.Add(Wood, D + 3), Is.EqualTo(3));
    }
    [Test] public void Add_raises_once_per_slot_touched()
    {
        var c = new ItemContainer(4);
        var seen = Watch(c);
        c.Add(Potion, 25);               // slots 0,1,2
        Assert.That(seen, Is.EquivalentTo(new[] { 0, 1, 2 }));
    }
    [Test] public void Remove_raises_for_emptied_slot()
    {
        var c = new ItemContainer(3);
        c.Add(Potion, 15);               // slot0 10, slot1 5
        var seen = Watch(c);
        c.Remove("potion", 5);
        Assert.That(seen, Is.EquivalentTo(new[] { 1 }));
        AssertSlot(c, 1, null, 0);
    }
    [Test] public void Clear_raises_only_for_filled_slots()
    {
        var c = new ItemContainer(4);
        c.Add(Sword, 1);
        c.Add(Stone, 1);                 // slot0 sword, slot1 stone
        var seen = Watch(c);
        c.Clear();
        Assert.That(seen, Is.EquivalentTo(new[] { 0, 1 }));
        for (int i = 0; i < 4; i++) AssertSlot(c, i, null, 0);
    }
    [Test] public void Sort_merges_and_orders_by_id()
    {
        var c = new ItemContainer(4);
        c.Add(Stone, 5);                 // slot0
        c.Add(Wood, 10);                 // slot1
        c.Add(Potion, 8);                // slot2
        c.Remove("stone", 5);            // slot0 empty
        c.Add(Stone, 3);                 // slot0 stone 3
        c.Add(Potion, 7);                // slot2 -> 10, slot3 -> 5
        c.Sort();
        AssertSlot(c, 0, "potion", 10);
        AssertSlot(c, 1, "potion", 5);
        AssertSlot(c, 2, "stone", 3);
        AssertSlot(c, 3, "wood", 10);
    }
    [Test] public void Sort_merges_split_stacks_and_puts_empty_slots_last()
    {
        var c = new ItemContainer(5);
        c.Add(Potion, 30);               // slots 0,1,2 full
        c.Remove("potion", 15);          // slot2 empty, slot1 5
        c.Add(Stone, 2);                 // slot2
        c.Add(Potion, 1);                // tops up slot1 -> 6
        c.Sort();
        AssertSlot(c, 0, "potion", 10);
        AssertSlot(c, 1, "potion", 6);
        AssertSlot(c, 2, "stone", 2);
        AssertSlot(c, 3, null, 0);
        AssertSlot(c, 4, null, 0);
    }
    [Test] public void Sort_uses_ordinal_order()
    {
        var c = new ItemContainer(3);
        c.Add(new ItemDefinition("apple", "Apple"), 1);
        c.Add(new ItemDefinition("Wood", "Wood"), 1);
        c.Add(new ItemDefinition("banana", "Banana"), 1);
        c.Sort();
        AssertSlot(c, 0, "Wood", 1);     // 'W' (87) sorts before 'a' (97)
        AssertSlot(c, 1, "apple", 1);
        AssertSlot(c, 2, "banana", 1);
    }
    [Test] public void Sort_respects_limit_of_one()
    {
        var c = new ItemContainer(4);
        c.Add(Wood, 1);
        c.Add(Sword, 2);
        c.Sort();
        AssertSlot(c, 0, "sword", 1);
        AssertSlot(c, 1, "sword", 1);
        AssertSlot(c, 2, "wood", 1);
    }
    [Test] public void Null_item_id_throws()
    {
        var c = new ItemContainer(1);
        Assert.Throws<ArgumentNullException>(() => c.Remove(null, 1));
        Assert.Throws<ArgumentNullException>(() => c.CountOf(null));
        Assert.Throws<ArgumentNullException>(() => c.Has(null, 1));
        Assert.Throws<ArgumentNullException>(() => new RecipeIngredient(null, 1));
    }
    [Test] public void TransferTo_moves_whole_stack()
    {
        var a = new ItemContainer(2);
        var b = new ItemContainer(2);
        a.Add(Wood, 7);
        Assert.That(a.TransferTo(b, 0), Is.EqualTo(7));
        AssertSlot(a, 0, null, 0);
        AssertSlot(b, 0, "wood", 7);
    }
    [Test] public void TransferTo_leaves_what_does_not_fit()
    {
        var a = new ItemContainer(1);
        var b = new ItemContainer(1);
        a.Add(Potion, 10);
        b.Add(Potion, 6);
        Assert.That(a.TransferTo(b, 0), Is.EqualTo(4));
        AssertSlot(a, 0, "potion", 6);
        AssertSlot(b, 0, "potion", 10);
    }
    [Test] public void TransferTo_from_empty_slot_moves_nothing()
    {
        var a = new ItemContainer(1);
        var b = new ItemContainer(1);
        Assert.That(a.TransferTo(b, 0), Is.EqualTo(0));
    }
    [Test] public void SpaceFor_counts_partial_and_empty_slots()
    {
        var c = new ItemContainer(3);
        Assert.That(c.SpaceFor(Potion), Is.EqualTo(30));
        c.Add(Potion, 4);
        c.Add(Stone, 1);
        Assert.That(c.SpaceFor(Potion), Is.EqualTo(6 + 10));
        Assert.That(c.SpaceFor(Wood), Is.EqualTo(D));
    }
}
