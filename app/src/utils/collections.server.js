const COLLECTIONS_QUERY = `#graphql
  query Collections($after: String) {
    collections(first: 50, after: $after, sortKey: TITLE) {
      nodes {
        id
        title
        handle
        description
        updatedAt
        productsCount { count }
        image { url altText }
        seo { title description }
        ruleSet { appliedDisjunctively }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
`;

const COLLECTION_CREATE_MUTATION = `#graphql
  mutation CollectionCreate($input: CollectionInput!) {
    collectionCreate(input: $input) {
      collection {
        id
        title
        handle
        description
        updatedAt
        productsCount { count }
        image { url altText }
        seo { title description }
        ruleSet { appliedDisjunctively }
      }
      userErrors { field message }
    }
  }
`;

const COLLECTION_PRODUCTS_QUERY = `#graphql
  query CollectionProducts($id: ID!, $after: String) {
    collection(id: $id) {
      id
      title
      products(first: 25, after: $after) {
        nodes {
          id
          title
          handle
          productType
          descriptionHtml
          tags
          seo { title description }
          featuredMedia { preview { image { url altText } } }
          media(first: 10) {
            nodes {
              id
              alt
              ... on MediaImage {
                image { url altText }
              }
            }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
`;

const PRODUCT_UPDATE_MUTATION = `#graphql
  mutation ProductUpdate($product: ProductUpdateInput!) {
    productUpdate(product: $product) {
      product { id title }
      userErrors { field message }
    }
  }
`;

const COLLECTION_UPDATE_MUTATION = `#graphql
  mutation CollectionUpdate($input: CollectionInput!) {
    collectionUpdate(input: $input) {
      collection { id title descriptionHtml }
      userErrors { field message }
    }
  }
`;

async function gql(admin, query, variables) {
    const response = await admin.graphql(query, { variables });
    const json = await response.json();
    if (json.errors?.length) {
        throw new Error(json.errors.map((e) => e.message).join("; "));
    }
    return json.data;
}

export async function getCollections(admin, after = null) {
    const data = await gql(admin, COLLECTIONS_QUERY, { after });
    return data.collections;
}

export async function getCollectionProducts(admin, id, after = null) {
    const data = await gql(admin, COLLECTION_PRODUCTS_QUERY, { id, after });
    return data.collection;
}

export async function updateProduct(admin, product) {
    const data = await gql(admin, PRODUCT_UPDATE_MUTATION, { product });
    const { userErrors } = data.productUpdate;
    return { id: product.id, ok: userErrors.length === 0, errors: userErrors };
}

export async function updateCollection(admin, input) {
    const data = await gql(admin, COLLECTION_UPDATE_MUTATION, { input });
    const { userErrors } = data.collectionUpdate;
    return { id: input.id, ok: userErrors.length === 0, errors: userErrors };
}

export async function createCollection(admin, input) {
    const data = await gql(admin, COLLECTION_CREATE_MUTATION, { input });
    const { collection, userErrors } = data.collectionCreate;
    return { collection, ok: userErrors.length === 0, errors: userErrors };
}

// Save many products, a few at a time, to stay inside Shopify rate limits.
export async function updateProductsInBatches(admin, products, size = 5) {
    const results = [];
    for (let i = 0; i < products.length; i += size) {
        const chunk = products.slice(i, i + size);
        results.push(...(await Promise.all(chunk.map((p) => updateProduct(admin, p)))));
    }
    return results;
}

const COLLECTION_PRODUCT_IDS_QUERY = `#graphql
  query CollectionProductIds($id: ID!, $after: String) {
    collection(id: $id) {
      products(first: 100, after: $after) {
        nodes { id title }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
`;

// Up to 500 products per collection (5 pages of 100).
export async function getAllCollectionProducts(admin, id, maxPages = 5) {
    const all = [];
    let after = null;
    for (let page = 0; page < maxPages; page += 1) {
        const data = await gql(admin, COLLECTION_PRODUCT_IDS_QUERY, { id, after });
        const products = data.collection?.products;
        if (!products) break;
        all.push(...products.nodes);
        if (!products.pageInfo.hasNextPage) break;
        after = products.pageInfo.endCursor;
    }
    return all;
}
const COLLECTION_PRODUCTS_DETAIL_QUERY = `#graphql
  query CollectionProductsDetail($id: ID!, $after: String) {
    collection(id: $id) {
      products(first: 50, after: $after) {
        nodes {
          id
          title
          handle
          productType
          descriptionHtml
          tags
          seo { title description }
          featuredMedia { preview { image { url altText } } }
          media(first: 10) {
            nodes {
              id
              alt
              ... on MediaImage {
                image { url altText }
              }
            }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
`;

// Full product data for one collection (up to maxPages x 50 products).
export async function getCollectionProductsDetailed(admin, id, maxPages = 6) {
    const all = [];
    let after = null;
    for (let page = 0; page < maxPages; page += 1) {
        const data = await gql(admin, COLLECTION_PRODUCTS_DETAIL_QUERY, { id, after });
        const products = data.collection?.products;
        if (!products) break;
        all.push(...products.nodes);
        if (!products.pageInfo.hasNextPage) break;
        after = products.pageInfo.endCursor;
    }
    return all;
}