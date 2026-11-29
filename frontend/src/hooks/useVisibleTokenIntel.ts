import { useQuery, useQueryClient } from "@tanstack/react-query";
import { loadVisibleIntel } from "../lib/intel";

export function useVisibleTokenIntel(
  mints: string[],
  kinds: ("security" | "opportunity" | "identity" | "quote")[] = ["security", "opportunity", "identity"],
  enabled = true,
) {
  const queryClient = useQueryClient();
  return useQuery({
    queryKey: ["token-intel", kinds, mints],
    enabled: enabled && mints.length > 0,
    staleTime: 60_000,
    queryFn: () => loadVisibleIntel(mints, queryClient, kinds),
  });
}
