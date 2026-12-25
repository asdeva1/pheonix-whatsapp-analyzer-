FROM node:22-slim
WORKDIR /srv
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY *.js ./
USER node
ENV HOST=0.0.0.0
CMD ["node", "index.js"]
