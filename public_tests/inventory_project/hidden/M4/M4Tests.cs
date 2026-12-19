// Milestone 4 (after turn 23): Save/Load, ItemDatabase, Load error handling, default limit 64, IsEmpty.
using System;
using System.Collections.Generic;
using NUnit.Framework;
using Crafting.Core;

[TestFixture]
public class M4Tests
{
    static ItemDefinition Wood => new ItemDefinition("wood", "Wood");
    static ItemDefinition Sword => new ItemDefinition("sword", "Sword", 1);

    static ItemDatabase Db()
    {
        var db = new ItemDatabase();
        db.Register(Wood);
        db.Register(Sword);
        return db;
    }
    static void AssertSlot(ItemContainer c, int i, string id, int count)
    {
        var s = c.GetSlot(i);
        if (id == null) { Assert.That(s, Is.Null, "slot " + i + " should be empty"); return; }
        Assert.That(s, Is.Not.Null, "slot " + i + " should hold " + id);
        Assert.That(s.Item.Id, Is.EqualTo(id), "slot " + i + " item");
        Assert.That(s.Count, Is.EqualTo(count), "slot " + i + " count");
    }

    [Test] public void Default_limit_is_64()
    {
        Assert.That(ItemContainer.DefaultMaxStack, Is.EqualTo(64));
        Assert.That(Wood.MaxStack, Is.EqualTo(64));
        Assert.That(Sword.MaxStack, Is.EqualTo(1));
    }
    [Test] public void Add_uses_64()
    {
        var c = new ItemContainer(2);
        Assert.That(c.Add(Wood, 130), Is.EqualTo(2));
        AssertSlot(c, 0, "wood", 64);
        AssertSlot(c, 1, "wood", 64);
    }
    [Test] public void Save_format()
    {
        var c = new ItemContainer(3);
        c.Add(Wood, 12);
        c.Add(Sword, 1);
        Assert.That(c.Save(), Is.EqualTo("wood:12\nsword:1\n-"));
    }
    [Test] public void Save_all_empty() => Assert.That(new ItemContainer(2).Save(), Is.EqualTo("-\n-"));
    [Test] public void Load_round_trip()
    {
        var c = new ItemContainer(4);
        c.Add(Wood, 70);
        c.Add(Sword, 1);
        c.Remove("wood", 64);            // highest first: slot1 6 -> empty, slot0 64 -> 6
        var back = ItemContainer.Load(c.Save(), Db().Get);
        Assert.That(back.SlotCount, Is.EqualTo(4));
        Assert.That(back.Save(), Is.EqualTo(c.Save()));
    }
    [Test] public void Load_builds_one_slot_per_line()
    {
        var c = ItemContainer.Load("-\nwood:3\n-", Db().Get);
        Assert.That(c.SlotCount, Is.EqualTo(3));
        AssertSlot(c, 0, null, 0);
        AssertSlot(c, 1, "wood", 3);
    }
    [TestCase("wood")]
    [TestCase("wood:")]
    [TestCase("wood:abc")]
    [TestCase("wood:0")]
    [TestCase("wood:-2")]
    [TestCase("wood:65")]
    [TestCase("sword:2")]
    [TestCase("-\nwood:1:2")]
    public void Load_malformed_line_throws_FormatException(string data) =>
        Assert.Throws<FormatException>(() => ItemContainer.Load(data, Db().Get));
    [Test] public void Load_unknown_id_from_database_throws_KeyNotFound() =>
        Assert.Throws<KeyNotFoundException>(() => ItemContainer.Load("gold:1", Db().Get));
    [Test] public void Load_null_lookup_result_throws_KeyNotFound() =>
        Assert.Throws<KeyNotFoundException>(() => ItemContainer.Load("gold:1", id => null));
    [Test] public void Database_register_get_tryget()
    {
        var db = Db();
        Assert.That(db.Count, Is.EqualTo(2));
        Assert.That(db.Get("wood").Id, Is.EqualTo("wood"));
        Assert.That(db.TryGet("sword", out var s), Is.True);
        Assert.That(s.MaxStack, Is.EqualTo(1));
        Assert.That(db.TryGet("gold", out var g), Is.False);
        Assert.That(g, Is.Null);
    }
    [Test] public void Database_duplicate_throws() =>
        Assert.Throws<InvalidOperationException>(() => Db().Register(new ItemDefinition("wood", "Other")));
    [Test] public void Database_missing_throws() =>
        Assert.Throws<KeyNotFoundException>(() => Db().Get("gold"));
    [Test] public void IsEmpty_tracks_contents()
    {
        var c = new ItemContainer(2);
        Assert.That(c.IsEmpty, Is.True);
        c.Add(Wood, 1);
        Assert.That(c.IsEmpty, Is.False);
        c.Remove("wood", 1);
        Assert.That(c.IsEmpty, Is.True);
    }
    [Test] public void SpaceFor_uses_64()
    {
        var a = new ItemContainer(1);
        Assert.That(a.SpaceFor(Wood), Is.EqualTo(64));
    }
}
