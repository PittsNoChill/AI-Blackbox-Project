using System;

namespace Crafting.Core
{
    public sealed class RecipeIngredient
    {
        public RecipeIngredient(string itemId, int count)
        {
            ItemId = itemId ?? throw new ArgumentNullException(nameof(itemId));
            Count = count;
        }

        public string ItemId { get; }
        public int Count { get; }
    }

    public sealed class Recipe
    {
        public Recipe(string id, RecipeIngredient[] inputs, ItemDefinition output, int outputCount)
        {
            Id = id;
            Inputs = inputs;
            Output = output;
            OutputCount = outputCount;
        }

        public string Id { get; }
        public RecipeIngredient[] Inputs { get; }
        public ItemDefinition Output { get; }
        public int OutputCount { get; }
    }
}
