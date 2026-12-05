import { useLoaderData } from "react-router";
import { authenticate } from "../shopify.server";
import { AgentChatWorkspace } from "../src/components/chat/AgentChatWorkspace";
import polarisStyles from "@shopify/polaris/build/esm/styles.css?url";

export const links = () => [{ rel: "stylesheet", href: polarisStyles }];

export const loader = async ({ request }) => {
  const { session } = await authenticate.admin(request);

  return {
    shop: session?.shop || "",
  };
};

export default function AgentChatRoute() {
  const { shop } = useLoaderData();

  return <AgentChatWorkspace shopDomain={shop} />;
}
