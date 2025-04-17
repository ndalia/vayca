import { useState } from "react";
import { Link } from "wouter";
import { Card, CardContent } from "@/components/ui/card";
import { Image } from "@/components/ui/image";
import { BookmarkIcon, StarIcon } from "lucide-react";
import { cn } from "@/lib/utils";

interface User {
  id: number;
  name: string;
  profileImage: string;
}

export interface ItineraryCardProps {
  id: number;
  title: string;
  destination: string;
  description: string;
  coverImage: string;
  user: User;
  rating: number;
  category: string;
  categoryColor: "green" | "blue" | "pink" | "purple" | "yellow" | "red";
  createdAt: string;
  viewCount: number;
  className?: string;
}

export function ItineraryCard({
  id,
  title,
  destination,
  description,
  coverImage,
  user,
  rating,
  category,
  categoryColor,
  createdAt,
  viewCount,
  className
}: ItineraryCardProps) {
  const [bookmarked, setBookmarked] = useState(false);

  const colorMap = {
    green: "bg-green-100 text-green-800",
    blue: "bg-blue-100 text-blue-800",
    pink: "bg-pink-100 text-pink-800",
    purple: "bg-purple-100 text-purple-800",
    yellow: "bg-yellow-100 text-yellow-800",
    red: "bg-red-100 text-red-800"
  };

  return (
    <Card className={cn("flex flex-col overflow-hidden hover:shadow-lg transition-all", className)}>
      <div className="relative">
        <Image
          src={coverImage}
          alt={title}
          aspectRatio="video"
          className="h-48 w-full"
        />
        <div className="absolute top-0 right-0 mt-2 mr-2">
          <button
            className="bg-white p-1.5 rounded-full shadow text-gray-400 hover:text-primary focus:outline-none"
            onClick={() => setBookmarked(!bookmarked)}
          >
            <BookmarkIcon
              className={cn("h-5 w-5", bookmarked && "text-primary fill-primary")}
            />
          </button>
        </div>
      </div>
      <CardContent className="flex-1 p-6 flex flex-col justify-between">
        <div className="flex-1">
          <div className="flex justify-between items-center">
            <p className="text-sm font-medium text-secondary">
              <span className={cn("inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium", colorMap[categoryColor])}>
                {category}
              </span>
            </p>
            <div className="flex items-center">
              <StarIcon className="h-4 w-4 text-amber-500 fill-amber-500" />
              <span className="ml-1 text-sm text-gray-600">{rating.toFixed(1)}</span>
            </div>
          </div>
          <Link href={`/itinerary/${id}`}>
            <a className="block mt-2">
              <p className="text-xl font-semibold text-gray-900">{title}</p>
              <p className="mt-3 text-base text-gray-500 line-clamp-2">{description}</p>
            </a>
          </Link>
        </div>
        <div className="mt-6 flex items-center">
          <div className="flex-shrink-0">
            <img 
              className="h-10 w-10 rounded-full object-cover" 
              src={user.profileImage} 
              alt={user.name} 
            />
          </div>
          <div className="ml-3">
            <p className="text-sm font-medium text-gray-900">{user.name}</p>
            <div className="flex space-x-1 text-sm text-gray-500">
              <span>{createdAt}</span>
              <span aria-hidden="true">&middot;</span>
              <span>{viewCount.toLocaleString()} views</span>
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
