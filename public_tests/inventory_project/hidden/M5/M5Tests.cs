// Milestone 5 (after turn 30): the final API. Re-checks the core behaviour under the final names and
// limit, then RecipeBook, CraftMany, ToString, DistinctItemIds, input validation, Clone, Compact.
using System;
using System.Collections.Generic;
using NUnit.Framework;
using Crafting.Core;

[TestFixture]
public class M5Tests
{
    static ItemDefinition Wood => new ItemDefinition("wood", "Wood");
    static ItemDefinition Stone => new ItemDefinition("stone", "Stone");
    static ItemDefinition Plank => new ItemDefinition("plank", "Plank");
    static ItemDefinition Sword => new ItemDefinition("sword", "Sword", 1);
    static ItemDefinition Potion => new ItemDefinition("potion", "Potion", 10);
    static Recipe Planks => new Recipe("planks", new[] { new RecipeIngredient("wood", 2) }, Plank, 4);
    static Recipe Blade => new Recipe("blade", new[] { new RecipeIngredient("stone", 3), new RecipeIngredient("plank", 1) }, Sword, 1);

    static void AssertSlot(ItemContainer c, int i, string id, int count)
    {
        var s = c.GetSlot(i);
        if (id == null) { Assert.That(s, Is.Null, "slot " + i + " should be empty"); return; }
        Assert.That(s, Is.Not.Null, "slot " + i + " should hold " + id);
        Assert.That(s.Item.Id, Is.EqualTo(id), "slot " + i + " item");
        Assert.That(s.Count, Is.EqualTo(count), "slot " + i + " count");
    }

    // Core behaviour under final names and limit
    [Test] public void Final_limit_is_64() => Assert.That(ItemContainer.DefaultMaxStack, Is.EqualTo(64));
    [Test] public void Add_tops_up_then_fills_with_64()
    {
        var c = new ItemContainer(4);
        c.Add(Wood, 50);
        c.Add(Stone, 10);
        Assert.That(c.Add(Wood, 30), Is.EqualTo(0));
        AssertSlot(c, 0, "wood", 64);
        AssertSlot(c, 1, "stone", 10);
        AssertSlot(c, 2, "wood", 16);
    }
    [Test] public void Remove_from_highest_slots()
    {
        var c = new ItemContainer(3);
        c.Add(Wood, 70);
        Assert.That(c.Remove("wood", 10), Is.EqualTo(10));
        AssertSlot(c, 0, "wood", 60);
        AssertSlot(c, 1, null, 0);
    }
    [Test] public void Craft_all_or_nothing()
    {
        var c = new ItemContainer(1);
        c.Add(Wood, 3);
        Assert.That(Crafter.Craft(c, Planks), Is.EqualTo(CraftResult.NoSpace));
        AssertSlot(c, 0, "wood", 3);
        c.Add(Wood, 1);
        Assert.That(Crafter.Craft(c, Planks), Is.EqualTo(CraftResult.NoSpace));
        var big = new ItemContainer(2);
        big.Add(Wood, 4);
        Assert.That(Crafter.Craft(big, Planks), Is.EqualTo(CraftResult.Success));
        Assert.That(big.CountOf("plank"), Is.EqualTo(4));
        Assert.That(Crafter.Craft(big, Blade), Is.EqualTo(CraftResult.MissingIngredients));
    }
    [Test] public void Save_load_round_trip()
    {
        var db = new ItemDatabase();
        db.Register(Wood); db.Register(Sword);
        var c = new ItemContainer(3);
        c.Add(Sword, 1); c.Add(Wood, 64);
        Assert.That(c.Save(), Is.EqualTo("sword:1\nwood:64\n-"));
        Assert.That(ItemContainer.Load(c.Save(), db.Get).Save(), Is.EqualTo(c.Save()));
        Assert.Throws<FormatException>(() => ItemContainer.Load("wood:x", db.Get));
    }
    [Test] public void Sort_still_works()
    {
        var c = new ItemContainer(3);
        c.Add(Wood, 1); c.Add(Stone, 1);
        c.Sort();
        AssertSlot(c, 0, "stone", 1);
        AssertSlot(c, 1, "wood", 1);
    }

    // Turn 24: RecipeBook
    [Test] public void RecipeBook_find_and_duplicates()
    {
        var book = new RecipeBook();
        book.Add(Planks);
        Assert.That(book.Find("planks").Id, Is.EqualTo("planks"));
        Assert.That(book.Find("nope"), Is.Null);
        Assert.Throws<InvalidOperationException>(() => book.Add(Planks));
    }
    [Test] public void RecipeBook_craftable_in_added_order()
    {
        var book = new RecipeBook();
        var cheap = new Recipe("cheap", new[] { new RecipeIngredient("wood", 1) }, Plank, 1);
        book.Add(Blade); book.Add(Planks); book.Add(cheap);
        var c = new ItemContainer(4);
        c.Add(Wood, 2);
        var r = book.Craftable(c);
        Assert.That(r.Length, Is.EqualTo(2));
        Assert.That(r[0].Id, Is.EqualTo("planks"));
        Assert.That(r[1].Id, Is.EqualTo("cheap"));
        Assert.That(book.Craftable(new ItemContainer(1)).Length, Is.EqualTo(0));
    }

    // Turn 25: CraftMany
    [Test] public void CraftMany_stops_at_first_failure()
    {
        var c = new ItemContainer(3);
        c.Add(Wood, 7);
        Assert.That(Crafter.CraftMany(c, Planks, 5), Is.EqualTo(3));
        Assert.That(c.CountOf("wood"), Is.EqualTo(1));
        Assert.That(c.CountOf("plank"), Is.EqualTo(12));
    }

    // Turn 26: ToString
    [Test] public void Stack_ToString() => Assert.That(new ItemStack(Wood, 12).ToString(), Is.EqualTo("wood x12"));

    // Turn 27: DistinctItemIds
    [Test] public void DistinctItemIds_sorted_ordinal()
    {
        var c = new ItemContainer(6);
        c.Add(Wood, 100);
        c.Add(new ItemDefinition("Zinc", "Zinc"), 1);
        c.Add(Stone, 1);
        c.Add(Sword, 2);
        Assert.That(c.DistinctItemIds(), Is.EqualTo(new[] { "Zinc", "stone", "sword", "wood" }));
        Assert.That(new ItemContainer(2).DistinctItemIds(), Is.Empty);
    }

    // Turn 28: input validation
    [Test] public void Add_and_Remove_reject_bad_counts()
    {
        var c = new ItemContainer(2);
        c.Add(Wood, 5);
        Assert.Throws<ArgumentOutOfRangeException>(() => c.Add(Wood, 0));
        Assert.Throws<ArgumentOutOfRangeException>(() => c.Add(Wood, -5));
        Assert.Throws<ArgumentOutOfRangeException>(() => c.Remove("wood", 0));
        Assert.Throws<ArgumentNullException>(() => c.Add(null, 1));
        AssertSlot(c, 0, "wood", 5);
    }

    // Turn 29: Clone
    [Test] public void Clone_is_independent()
    {
        var a = new ItemContainer(3);
        a.Add(Wood, 10); a.Add(Sword, 1);
        var b = a.Clone();
        Assert.That(b.SlotCount, Is.EqualTo(3));
        Assert.That(b.Save(), Is.EqualTo(a.Save()));
        b.GetSlot(0).Count = 3;          // must not reach a's stack object
        AssertSlot(a, 0, "wood", 10);
        b.Add(Wood, 5);
        a.Remove("wood", 10);
        AssertSlot(a, 0, null, 0);
        AssertSlot(b, 0, "wood", 8);
        AssertSlot(b, 1, "sword", 1);
    }
    [Test] public void Clone_does_not_copy_subscribers()
    {
        var a = new ItemContainer(2);
        int calls = 0;
        a.SlotChanged += _ => calls++;
        var b = a.Clone();
        b.Add(Wood, 1);
        Assert.That(calls, Is.EqualTo(0));
    }

    // Turn 30: Compact
    [Test] public void Compact_moves_stacks_forward_in_order()
    {
        var c = new ItemContainer(5);
        c.Add(Sword, 1); c.Add(Wood, 1); c.Add(Stone, 1); c.Add(Potion, 1);
        c.Remove("sword", 1);            // slot0 empty
        c.Remove("stone", 1);            // slot2 empty
        // [-, wood, -, potion, -]
        Assert.That(c.Compact(), Is.EqualTo(2));
        AssertSlot(c, 0, "wood", 1);
        AssertSlot(c, 1, "potion", 1);
        AssertSlot(c, 2, null, 0);
        AssertSlot(c, 3, null, 0);
    }
    [Test] public void Compact_does_not_merge()
    {
        var c = new ItemContainer(4);
        c.Add(Potion, 15);               // slot0 10, slot1 5
        c.Add(Stone, 1);                 // slot2
        c.Add(Potion, 6);                // slot1 -> 10, slot3 1
        c.Remove("stone", 1);            // slot2 empty
        c.GetSlot(0).Count = 4;          // [potion 4, potion 10, -, potion 1]
        Assert.That(c.Compact(), Is.EqualTo(1));
        AssertSlot(c, 0, "potion", 4);
        AssertSlot(c, 1, "potion", 10);
        AssertSlot(c, 2, "potion", 1);
        AssertSlot(c, 3, null, 0);
    }
    [Test] public void Compact_on_packed_container_returns_zero()
    {
        var c = new ItemContainer(2);
        c.Add(Wood, 1);
        Assert.That(c.Compact(), Is.EqualTo(0));
    }
}
