namespace Crafting.Core
{
    public enum CraftResult { Success, MissingIngredients, NoSpace }

    public static class Crafter
    {
        public static bool CanCraft(ItemContainer container, Recipe recipe)
        {
            var inputs = recipe.Inputs;
            for (int i = 0; i < inputs.Length; i++)
            {
                int needed = 0;
                for (int j = 0; j < inputs.Length; j++)
                    if (inputs[j].ItemId == inputs[i].ItemId) needed += inputs[j].Count;
                if (container.CountOf(inputs[i].ItemId) < needed) return false;
            }
            return true;
        }

        public static CraftResult Craft(ItemContainer container, Recipe recipe)
        {
            if (!CanCraft(container, recipe)) return CraftResult.MissingIngredients;

            var trial = container.Clone();
            RemoveInputs(trial, recipe);
            if (trial.Add(recipe.Output, recipe.OutputCount) > 0) return CraftResult.NoSpace;

            RemoveInputs(container, recipe);
            container.Add(recipe.Output, recipe.OutputCount);
            return CraftResult.Success;
        }

        public static int CraftMany(ItemContainer container, Recipe recipe, int times)
        {
            int done = 0;
            while (done < times && Craft(container, recipe) == CraftResult.Success) done++;
            return done;
        }

        static void RemoveInputs(ItemContainer container, Recipe recipe)
        {
            foreach (var input in recipe.Inputs)
                if (input.Count > 0) container.Remove(input.ItemId, input.Count);
        }
    }
}
