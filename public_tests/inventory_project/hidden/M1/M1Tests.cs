// Milestone 1 (after turn 6): ItemDefinition, ItemStack, Inventory with Add/Remove/CountOf/Has; limit 99.
using System;
using NUnit.Framework;
using Crafting.Core;

[TestFixture]
public class M1Tests
{
    static ItemDefinition Wood => new ItemDefinition("wood", "Wood");
    static ItemDefinition Stone => new ItemDefinition("stone", "Stone");

    static void AssertSlot(Inventory inv, int i, string id, int count)
    {
        var s = inv.GetSlot(i);
        if (id == null) { Assert.That(s, Is.Null, "slot " + i + " should be empty"); return; }
        Assert.That(s, Is.Not.Null, "slot " + i + " should hold " + id);
        Assert.That(s.Item.Id, Is.EqualTo(id), "slot " + i + " item");
        Assert.That(s.Count, Is.EqualTo(count), "slot " + i + " count");
    }

    [Test] public void Definition_keeps_id_and_name()
    {
        var d = new ItemDefinition("wood", "Oak Wood");
        Assert.That(d.Id, Is.EqualTo("wood"));
        Assert.That(d.DisplayName, Is.EqualTo("Oak Wood"));
    }
    [Test] public void Definition_rejects_empty_id()
    {
        Assert.Throws(Is.InstanceOf<ArgumentException>(), () => new ItemDefinition("", "X"));
        Assert.Throws(Is.InstanceOf<ArgumentException>(), () => new ItemDefinition(null, "X"));
    }
    [Test] public void Stack_count_is_settable()
    {
        var s = new ItemStack(Wood, 5);
        s.Count = 7;
        Assert.That(s.Count, Is.EqualTo(7));
        Assert.That(s.Item.Id, Is.EqualTo("wood"));
    }
    [Test] public void Default_max_stack_is_99() => Assert.That(Inventory.DefaultMaxStack, Is.EqualTo(99));
    [Test] public void New_inventory_is_empty()
    {
        var inv = new Inventory(3);
        Assert.That(inv.SlotCount, Is.EqualTo(3));
        for (int i = 0; i < 3; i++) AssertSlot(inv, i, null, 0);
    }
    [Test] public void Slot_count_below_one_throws() => Assert.Throws<ArgumentOutOfRangeException>(() => new Inventory(0));
    [Test] public void Bad_index_throws()
    {
        var inv = new Inventory(2);
        Assert.Throws<ArgumentOutOfRangeException>(() => inv.GetSlot(2));
        Assert.Throws<ArgumentOutOfRangeException>(() => inv.GetSlot(-1));
    }
    [Test] public void Add_that_fits_returns_zero()
    {
        var inv = new Inventory(2);
        Assert.That(inv.Add(Wood, 10), Is.EqualTo(0));
        AssertSlot(inv, 0, "wood", 10);
        Assert.That(inv.CountOf("wood"), Is.EqualTo(10));
    }
    [Test] public void Add_tops_up_existing_stack_before_empty_slots()
    {
        var inv = new Inventory(4);
        inv.Add(Wood, 50);
        inv.Add(Stone, 10);
        Assert.That(inv.Add(Wood, 60), Is.EqualTo(0));
        AssertSlot(inv, 0, "wood", 99);
        AssertSlot(inv, 1, "stone", 10);
        AssertSlot(inv, 2, "wood", 11);
        AssertSlot(inv, 3, null, 0);
    }
    [Test] public void Add_returns_leftover_when_full()
    {
        var inv = new Inventory(2);
        Assert.That(inv.Add(Wood, 250), Is.EqualTo(52));
        AssertSlot(inv, 0, "wood", 99);
        AssertSlot(inv, 1, "wood", 99);
    }
    [Test] public void Add_matches_by_id_not_instance()
    {
        var inv = new Inventory(2);
        inv.Add(new ItemDefinition("wood", "Wood"), 5);
        inv.Add(new ItemDefinition("wood", "Wood"), 5);
        AssertSlot(inv, 0, "wood", 10);
        AssertSlot(inv, 1, null, 0);
    }
    [Test] public void Remove_takes_from_highest_slots_first()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 110);              // slot0 99, slot1 11
        Assert.That(inv.Remove("wood", 20), Is.EqualTo(20));
        AssertSlot(inv, 0, "wood", 90);
        AssertSlot(inv, 1, null, 0);
    }
    [Test] public void Remove_more_than_held_returns_amount_held()
    {
        var inv = new Inventory(2);
        inv.Add(Wood, 5);
        Assert.That(inv.Remove("wood", 9), Is.EqualTo(5));
        Assert.That(inv.CountOf("wood"), Is.EqualTo(0));
        AssertSlot(inv, 0, null, 0);
    }
    [Test] public void Remove_unknown_item_returns_zero()
    {
        var inv = new Inventory(1);
        Assert.That(inv.Remove("gold", 3), Is.EqualTo(0));
    }
    [Test] public void Has_checks_total_across_slots()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 150);
        Assert.That(inv.Has("wood", 150), Is.True);
        Assert.That(inv.Has("wood", 151), Is.False);
        Assert.That(inv.Has("stone", 1), Is.False);
    }
}
