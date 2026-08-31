CREATE TABLE "youtube_oauth_credentials" (
	"id" text PRIMARY KEY DEFAULT 'default' NOT NULL,
	"refresh_token_ciphertext" text,
	"scopes" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"channel_id" text,
	"channel_title" text,
	"oauth_state_hash" varchar(64),
	"oauth_state_expires_at" timestamp with time zone,
	"connected_at" timestamp with time zone,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
