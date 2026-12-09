using System;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Models;

namespace SpireReview.Protocol;

// Same code in the live recorder and isolated host. Only detached relics get an
// owner assigned: no clone is inserted into a player's inventory or activated.
public sealed record RelicEvidence(string digest, string[] ids, int[] counters)
{
    public static RelicEvidence? Capture(Player player)
    {
        try
        {
            var saved = player.Relics.Select(r => r.ToSerializable()).ToArray();
            var digest = Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(saved, Options)));
            var counters = new int[saved.Length];
            for (int i = 0; i < saved.Length; i++)
            {
                var restored = RelicModel.FromSerializable(saved[i]);
                restored.Owner = player;
                counters[i] = restored.ShowCounter ? restored.DisplayAmount : -1;
            }
            return new(digest, saved.Select(r => r.Id!.Entry).ToArray(), counters);
        }
        catch (Exception)
        {
            // Unsupported saves (including modded relics) cannot certify a branch.
            return null;
        }
    }

    private static readonly JsonSerializerOptions Options = new() { IncludeFields = true };
}
