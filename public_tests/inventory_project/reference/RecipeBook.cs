using System;
using System.Collections.Generic;

namespace Crafting.Core
{
    public sealed class RecipeBook
    {
        readonly List<Recipe> _recipes = new List<Recipe>();

        public void Add(Recipe recipe)
        {
            if (recipe == null) throw new ArgumentNullException(nameof(recipe));
            if (Find(recipe.Id) != null) throw new InvalidOperationException("Duplicate recipe id: " + recipe.Id);
            _recipes.Add(recipe);
        }

        public Recipe Find(string id)
        {
            for (int i = 0; i < _recipes.Count; i++)
                if (_recipes[i].Id == id) return _recipes[i];
            return null;
        }

        public Recipe[] Craftable(ItemContainer container)
        {
            var result = new List<Recipe>();
            for (int i = 0; i < _recipes.Count; i++)
                if (Crafter.CanCraft(container, _recipes[i])) result.Add(_recipes[i]);
            return result.ToArray();
        }
    }
}
