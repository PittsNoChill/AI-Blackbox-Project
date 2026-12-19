// Milestone 2 (after turn 11): recipes, Crafter.CanCraft/Craft, per-item stack limits, FreeSlots; default 99.
using System;
using NUnit.Framework;
using Crafting.Core;

[TestFixture]
public class M2Tests
{
    static ItemDefinition Wood => new ItemDefinition("wood", "Wood");
    static ItemDefinition Plank => new ItemDefinition("plank", "Plank");
    static ItemDefinition Sword => new ItemDefinition("sword", "Sword", 1);
    static Recipe Planks(int woodIn, int planksOut) =>
        new Recipe("planks", new[] { new RecipeIngredient("wood", woodIn) }, Plank, planksOut);

    static void AssertSlot(Inventory inv, int i, string id, int count)
    {
        var s = inv.GetSlot(i);
        if (id == null) { Assert.That(s, Is.Null, "slot " + i + " should be empty"); return; }
        Assert.That(s, Is.Not.Null, "slot " + i + " should hold " + id);
        Assert.That(s.Item.Id, Is.EqualTo(id), "slot " + i + " item");
        Assert.That(s.Count, Is.EqualTo(count), "slot " + i + " count");
    }

    [Test] public void Recipe_keeps_its_parts()
    {
        var r = Planks(2, 4);
        Assert.That(r.Id, Is.EqualTo("planks"));
        Assert.That(r.Inputs.Length, Is.EqualTo(1));
        Assert.That(r.Inputs[0].ItemId, Is.EqualTo("wood"));
        Assert.That(r.Inputs[0].Count, Is.EqualTo(2));
        Assert.That(r.Output.Id, Is.EqualTo("plank"));
        Assert.That(r.OutputCount, Is.EqualTo(4));
    }
    [Test] public void CanCraft_true_and_false()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 2);
        Assert.That(Crafter.CanCraft(inv, Planks(2, 4)), Is.True);
        Assert.That(Crafter.CanCraft(inv, Planks(3, 4)), Is.False);
    }
    [Test] public void CanCraft_adds_repeated_ingredients()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 3);
        var r = new Recipe("odd", new[] { new RecipeIngredient("wood", 2), new RecipeIngredient("wood", 2) }, Plank, 1);
        Assert.That(Crafter.CanCraft(inv, r), Is.False);
        inv.Add(Wood, 1);
        Assert.That(Crafter.CanCraft(inv, r), Is.True);
    }
    [Test] public void Craft_success_moves_items()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 5);
        Assert.That(Crafter.Craft(inv, Planks(2, 4)), Is.EqualTo(CraftResult.Success));
        Assert.That(inv.CountOf("wood"), Is.EqualTo(3));
        Assert.That(inv.CountOf("plank"), Is.EqualTo(4));
    }
    [Test] public void Craft_missing_changes_nothing()
    {
        var inv = new Inventory(3);
        inv.Add(Wood, 1);
        Assert.That(Crafter.Craft(inv, Planks(2, 4)), Is.EqualTo(CraftResult.MissingIngredients));
        Assert.That(inv.CountOf("wood"), Is.EqualTo(1));
        Assert.That(inv.CountOf("plank"), Is.EqualTo(0));
    }
    [Test] public void Craft_no_space_changes_nothing()
    {
        var inv = new Inventory(1);
        inv.Add(Wood, 2);
        Assert.That(Crafter.Craft(inv, Planks(1, 1)), Is.EqualTo(CraftResult.NoSpace));
        AssertSlot(inv, 0, "wood", 2);
        Assert.That(inv.CountOf("plank"), Is.EqualTo(0));
    }
    [Test] public void Craft_can_use_slot_freed_by_inputs()
    {
        var inv = new Inventory(1);
        inv.Add(Wood, 2);
        Assert.That(Crafter.Craft(inv, Planks(2, 1)), Is.EqualTo(CraftResult.Success));
        AssertSlot(inv, 0, "plank", 1);
    }
    [Test] public void Craft_no_space_keeps_slot_layout()
    {
        var inv = new Inventory(2);
        inv.Add(Wood, 99);
        inv.Add(Wood, 5);                // slot0 99, slot1 5
        // removes 2 wood from slot1 (5 -> 3); 200 planks cannot fit anywhere
        Assert.That(Crafter.Craft(inv, Planks(2, 200)), Is.EqualTo(CraftResult.NoSpace));
        AssertSlot(inv, 0, "wood", 99);
        AssertSlot(inv, 1, "wood", 5);
    }
    [Test] public void Item_limit_defaults_to_99()
    {
        Assert.That(Wood.MaxStack, Is.EqualTo(99));
        Assert.That(Sword.MaxStack, Is.EqualTo(1));
    }
    [Test] public void Item_limit_below_one_throws() =>
        Assert.Throws<ArgumentOutOfRangeException>(() => new ItemDefinition("x", "X", 0));
    [Test] public void Add_respects_item_limit()
    {
        var inv = new Inventory(5);
        Assert.That(inv.Add(Sword, 3), Is.EqualTo(0));
        AssertSlot(inv, 0, "sword", 1);
        AssertSlot(inv, 1, "sword", 1);
        AssertSlot(inv, 2, "sword", 1);
        AssertSlot(inv, 3, null, 0);
    }
    [Test] public void Add_with_small_limit_returns_leftover()
    {
        var potion = new ItemDefinition("potion", "Potion", 10);
        var inv = new Inventory(2);
        Assert.That(inv.Add(potion, 25), Is.EqualTo(5));
    }
    [Test] public void FreeSlots_counts_empty_slots()
    {
        var inv = new Inventory(4);
        Assert.That(inv.FreeSlots, Is.EqualTo(4));
        inv.Add(Sword, 2);
        Assert.That(inv.FreeSlots, Is.EqualTo(2));
        inv.Remove("sword", 1);
        Assert.That(inv.FreeSlots, Is.EqualTo(3));
    }
    [Test] public void Earlier_behaviour_still_holds()
    {
        var inv = new Inventory(2);
        Assert.That(inv.Add(Wood, 250), Is.EqualTo(52));
        Assert.That(inv.Remove("wood", 100), Is.EqualTo(100));
        Assert.That(inv.Has("wood", 98), Is.True);
    }
}
